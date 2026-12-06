"""2.1.1: Art Mode on, waking the TV first (art_mode_on), in virtual time.

Field evidence (2026-12-04, the user's 2022 Frame on Wi-Fi): fully off, the
TV answered REST with PowerState on 5 s after the magic packet, in normal TV
mode; set_artmode worked about 65 s later. A TV that has just woken can
answer REST before its Art channel takes commands.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.samsung_frame_art_director import art_mode_on
from custom_components.samsung_frame_art_director.api import (
    TV_ASLEEP_MESSAGE,
    SamsungFrameClient,
    TvAsleepError,
    TvResetError,
)

PKG = "custom_components.samsung_frame_art_director"
WOL = {"use_wol_before_on": True, "mac_address": "d0:c2:4e:31:6b:ba"}


class Clock:
    """Virtual time for art_mode_on's waits."""

    def __init__(self) -> None:
        self.t = 0.0

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += seconds
        await asyncio.sleep(0)


@pytest.fixture
def clock():
    c = Clock()
    with patch.object(art_mode_on, "_now", c.now), patch.object(art_mode_on, "_sleep", c.sleep):
        yield c


def _tv(clock, *, awake_at: float | None, art_at: float | None, ready: bool = True):
    """A TV that reports PowerState on from ``awake_at`` and enters Art Mode
    from ``art_at`` (None: never)."""
    client = MagicMock()
    client.host = "192.168.1.50"
    client.tv_ready = ready
    client.async_tv_awake = AsyncMock(
        side_effect=lambda: awake_at is not None and clock.t >= awake_at
    )
    client.set_times = []

    async def _set(enabled, verify=False):
        client.set_times.append(clock.t)
        if awake_at is None or clock.t < awake_at:
            raise TvAsleepError
        if not verify:
            return  # unverified: a TV that did not switch is only logged
        if art_at is None or clock.t < art_at:
            # REST is up but the Art channel is not ready, or the TV stays in TV mode.
            raise HomeAssistantError(f"Art Mode is still off on {client.host}; the TV did not switch on")

    client.async_set_artmode = AsyncMock(side_effect=_set)
    return client


def _wol(clock):
    async def _send(_hass, opts, _client):
        if not (opts and opts.get("use_wol_before_on") and opts.get("mac_address")):
            return False
        clock.t += 3  # the WoL helper waits 3 s after the packet
        return True

    return AsyncMock(side_effect=_send)


async def test_rest_answers_at_5_s_art_at_20_s_art_mode_is_reached_by_retry(hass, clock):
    client = _tv(clock, awake_at=5, art_at=20)
    kick = MagicMock()
    wol = _wol(clock)
    with patch(f"{PKG}.async_send_wake_on_lan", wol):
        await art_mode_on.async_turn_art_mode_on(hass, WOL, client, kick)
    wol.assert_awaited_once()
    kick.assert_called()
    assert client.set_times[0] == pytest.approx(5, abs=art_mode_on.WAKE_POLL_SECONDS)
    assert len(client.set_times) > 1, "retried"
    assert client.set_times[-1] >= 20
    assert client.set_times[-1] <= 20 + art_mode_on.ART_ON_RETRY_INTERVAL
    gaps = [b - a for a, b in zip(client.set_times, client.set_times[1:], strict=False)]
    assert all(g == art_mode_on.ART_ON_RETRY_INTERVAL for g in gaps), gaps
    assert 3 <= art_mode_on.ART_ON_RETRY_INTERVAL <= 5


async def test_the_tv_never_answers(hass, clock):
    client = _tv(clock, awake_at=None, art_at=None)
    with (
        patch(f"{PKG}.async_send_wake_on_lan", _wol(clock)),
        pytest.raises(TvAsleepError, match="Sent Wake-on-LAN; the TV did not answer within 60 s"),
    ):
        await art_mode_on.async_turn_art_mode_on(hass, WOL, client, MagicMock())
    assert client.set_times == [], "no Art Mode call to a TV that never answered"
    assert 60 <= clock.t <= 60 + 3 + art_mode_on.WAKE_POLL_SECONDS


async def test_the_tv_answers_but_art_mode_never_sticks(hass, clock):
    client = _tv(clock, awake_at=5, art_at=None)
    with (
        patch(f"{PKG}.async_send_wake_on_lan", _wol(clock)),
        pytest.raises(HomeAssistantError, match="Woke the TV but it did not enter Art Mode within 45 s"),
    ):
        await art_mode_on.async_turn_art_mode_on(hass, WOL, client, MagicMock())
    first = client.set_times[0]
    assert client.set_times[-1] - first <= 45
    assert len(client.set_times) >= 45 // art_mode_on.ART_ON_RETRY_INTERVAL


async def test_an_awake_tv_gets_art_mode_at_once_with_no_wake_wait(hass, clock):
    client = _tv(clock, awake_at=0, art_at=0)
    wol = _wol(clock)
    with patch(f"{PKG}.async_send_wake_on_lan", wol):
        await art_mode_on.async_turn_art_mode_on(hass, WOL, client, MagicMock())
    wol.assert_not_awaited()
    assert client.set_times == [0]
    assert clock.t == 0


async def test_an_awake_tv_in_tv_mode_is_switched_by_retry(hass, clock):
    """The HA automation's case: awake, in TV mode, Art Mode sticks at t=8 s."""
    client = _tv(clock, awake_at=0, art_at=8)
    await art_mode_on.async_turn_art_mode_on(hass, {}, client, MagicMock())
    assert client.set_times[0] == 0
    assert client.set_times[-1] >= 8


async def test_the_handshake_finishes_before_art_mode_is_tried(hass, clock):
    """Asleep since startup: REST on at 5 s, the kicked loop connects at 12 s."""
    client = _tv(clock, awake_at=5, art_at=0, ready=False)
    kick = MagicMock(side_effect=lambda: None)

    def _ready():
        return clock.t >= 12

    type(client).tv_ready = property(lambda _self: _ready())
    with patch(f"{PKG}.async_send_wake_on_lan", _wol(clock)):
        await art_mode_on.async_turn_art_mode_on(hass, WOL, client, kick)
    assert client.set_times[0] >= 12
    assert kick.call_count >= 2, "kicked after the packet and when REST came up"


async def test_a_reset_stops_the_retries(hass, clock):
    client = _tv(clock, awake_at=0, art_at=None)
    client.async_set_artmode = AsyncMock(side_effect=TvResetError("Art Mode on was stopped by a reset"))
    with pytest.raises(TvResetError):
        await art_mode_on.async_turn_art_mode_on(hass, {}, client, MagicMock())
    client.async_set_artmode.assert_awaited_once()


PK = {"use_power_key_on_off": True}


def _with_power_key(client):
    client.async_get_artmode_status = AsyncMock(return_value="off")  # TV mode
    client.async_send_key = AsyncMock()
    return client


async def test_an_awake_tv_in_tv_mode_never_gets_the_power_key(hass, clock):
    """Review fix: PowerState just read on, so KEY_POWER would toggle the TV
    (the user's Harmony TV -> Music case). The first set fails here."""
    client = _with_power_key(_tv(clock, awake_at=0, art_at=10))
    with patch(f"{PKG}.asyncio.sleep", AsyncMock()):
        await art_mode_on.async_turn_art_mode_on(hass, PK, client, MagicMock())
    assert len(client.set_times) > 1, "the first set failed and was retried"
    client.async_send_key.assert_not_awaited()


async def test_a_woken_tv_never_gets_the_power_key(hass, clock):
    client = _with_power_key(_tv(clock, awake_at=5, art_at=20))
    with patch(f"{PKG}.async_send_wake_on_lan", _wol(clock)), patch(f"{PKG}.asyncio.sleep", AsyncMock()):
        await art_mode_on.async_turn_art_mode_on(hass, {**WOL, **PK}, client, MagicMock())
    client.async_send_key.assert_not_awaited()


async def test_an_asleep_tv_without_wake_on_lan_gets_the_power_key_at_most_once(hass, clock):
    """Standby: REST does not report on, the Art channel answers 'off'."""
    client = MagicMock()
    client.host = "frame.local"
    client.tv_ready = True
    client.async_tv_awake = AsyncMock(return_value=False)
    client.async_get_artmode_status = AsyncMock(return_value="off")
    client.async_send_key = AsyncMock()

    async def _set(enabled, verify=False):
        if verify:
            raise HomeAssistantError("Art Mode is still off on frame.local; the TV did not switch on")

    client.async_set_artmode = AsyncMock(side_effect=_set)
    with patch(f"{PKG}.asyncio.sleep", AsyncMock()), pytest.raises(HomeAssistantError, match="still off"):
        await art_mode_on.async_turn_art_mode_on(hass, PK, client, MagicMock())
    client.async_send_key.assert_awaited_once_with("KEY_POWER")


# -- one sequence per client (review fix) ------------------------------------


async def test_concurrent_turn_ons_share_one_sequence(hass, clock):
    from custom_components.samsung_frame_art_director.runtime import SamsungFrameRuntimeData

    client = _with_power_key(_tv(clock, awake_at=5, art_at=20))
    runtime = SamsungFrameRuntimeData(client=client)
    wol = _wol(clock)
    kick = MagicMock()
    opts = {**WOL, **PK}
    with patch(f"{PKG}.async_send_wake_on_lan", wol):
        first = asyncio.create_task(art_mode_on.async_turn_art_mode_on(hass, opts, client, kick, runtime=runtime))
        await asyncio.sleep(0)
        second = asyncio.create_task(art_mode_on.async_turn_art_mode_on(hass, opts, client, kick, runtime=runtime))
        results = await asyncio.gather(first, second, return_exceptions=True)
    assert results == [None, None], results
    wol.assert_awaited_once()
    client.async_send_key.assert_not_awaited()
    # The joiner adds one quick verified apply after the shared sequence.
    sequence = [t for t in client.set_times if t < 20]
    assert len(client.set_times) == len(sequence) + 2, client.set_times
    assert runtime.art_on_task is None, "cleared when done"


async def test_a_joiner_gets_the_running_sequences_failure(hass, clock):
    from custom_components.samsung_frame_art_director.runtime import SamsungFrameRuntimeData

    client = _tv(clock, awake_at=None, art_at=None)
    runtime = SamsungFrameRuntimeData(client=client)
    wol = _wol(clock)
    with patch(f"{PKG}.async_send_wake_on_lan", wol):
        first = asyncio.create_task(art_mode_on.async_turn_art_mode_on(hass, WOL, client, MagicMock(), runtime=runtime))
        await asyncio.sleep(0)
        second = asyncio.create_task(art_mode_on.async_turn_art_mode_on(hass, WOL, client, MagicMock(), runtime=runtime))
        results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(r, TvAsleepError) and "did not answer" in str(r) for r in results), results
    wol.assert_awaited_once()
    assert client.set_times == []


async def test_reset_tv_connection_aborts_the_sequence_for_every_caller(hass):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.samsung_frame_art_director import button
    from custom_components.samsung_frame_art_director.runtime import SamsungFrameRuntimeData

    never = asyncio.Event()
    client = MagicMock()
    client.host = "frame.local"
    client.tv_ready = True
    client.async_reset_connection = AsyncMock()

    async def _probe():  # a REST probe that hangs
        await never.wait()

    client.async_tv_awake = AsyncMock(side_effect=_probe)
    entry = MockConfigEntry(domain="samsung_frame_art_director", data={"host": "frame.local"}, title="Living")
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    runtime = entry.runtime_data
    first = asyncio.create_task(art_mode_on.async_turn_art_mode_on(hass, WOL, client, MagicMock(), runtime=runtime))
    await asyncio.sleep(0)
    second = asyncio.create_task(art_mode_on.async_turn_art_mode_on(hass, WOL, client, MagicMock(), runtime=runtime))
    await asyncio.sleep(0)
    await button.FrameResetConnectionButton(entry).async_press()
    results = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 2)
    assert all(isinstance(r, TvResetError) for r in results), results
    assert "Reset TV connection" in str(results[0])
    client.async_reset_connection.assert_awaited_once()
    assert runtime.art_on_task is None


async def test_not_awake_without_wake_on_lan_gets_one_attempt(hass, clock):
    client = _tv(clock, awake_at=None, art_at=None)
    with pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE):
        await art_mode_on.async_turn_art_mode_on(hass, {"use_power_key_on_off": True}, client, MagicMock())
    assert client.set_times == [0]


async def test_the_retries_are_hard_bounded_behind_a_stuck_call(hass):
    """Real time: an attempt stuck behind the Art lock is cancelled at the bound."""
    client = MagicMock()
    client.host = "frame.local"
    client.tv_ready = True
    client.async_tv_awake = AsyncMock(return_value=True)
    never = asyncio.Event()

    async def _stuck(*_args, **_kwargs):  # waits behind a stuck Art lock holder
        await never.wait()

    client.async_set_artmode = AsyncMock(side_effect=_stuck)
    with (
        patch.object(art_mode_on, "ART_ON_RETRY_SECONDS", 0.1),
        patch.object(art_mode_on, "HARD_BOUND_GRACE", 0.1),
        pytest.raises(TvAsleepError),
    ):
        await asyncio.wait_for(art_mode_on.async_turn_art_mode_on(hass, {}, client, MagicMock()), 5)


async def test_the_art_lock_is_not_held_between_retries(hass, clock):
    client = SamsungFrameClient(hass, "frame.local", "REMOTE")
    calls = []

    async def _locked(enabled, *, verify=False):
        assert client._art_lock.locked()
        calls.append(clock.t)
        if len(calls) < 3:
            raise HomeAssistantError("Art Mode is still off on frame.local")

    real_sleep = clock.sleep

    async def _sleep(seconds):
        assert not client._art_lock.locked(), "the Art lock is free while waiting"
        await real_sleep(seconds)

    with (
        patch.object(client, "async_tv_awake", AsyncMock(return_value=True)),
        patch.object(client, "_async_set_artmode_locked", _locked),
        patch.object(art_mode_on, "_sleep", _sleep),
    ):
        client._tv_ready = True
        await art_mode_on.async_turn_art_mode_on(hass, {}, client, MagicMock())
    assert len(calls) == 3


# -- Off cancels a running On (2.1.5 review) -----------------------------------


def _blocked_on(hass):
    """A frame whose On sequence is stuck in its REST wake probe."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.samsung_frame_art_director.runtime import SamsungFrameRuntimeData

    never = asyncio.Event()
    client = MagicMock()
    client.host = "frame.local"
    client.tv_ready = True
    client.async_set_artmode = AsyncMock()

    async def _probe():
        await never.wait()

    client.async_tv_awake = AsyncMock(side_effect=_probe)
    entry = MockConfigEntry(domain="samsung_frame_art_director", data={"host": "frame.local"}, options=WOL)
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    return entry, client


async def test_art_mode_off_cancels_a_running_on_sequence(hass):
    entry, client = _blocked_on(hass)
    runtime = entry.runtime_data
    on = asyncio.create_task(art_mode_on.async_entity_set_art_mode(hass, entry, client, True))
    await asyncio.sleep(0.05)
    sequence = runtime.art_on_task
    assert sequence is not None and not sequence.done(), "On is running (blocked)"
    joiner = asyncio.create_task(
        art_mode_on.async_turn_art_mode_on(hass, WOL, client, MagicMock(), runtime=runtime)
    )
    await asyncio.sleep(0.05)

    await art_mode_on.async_entity_set_art_mode(hass, entry, client, False)

    assert sequence.cancelled(), "the On sequence was cancelled"
    for task in (on, joiner):
        with pytest.raises(TvResetError, match="cancelled by Art Mode off"):
            await asyncio.wait_for(task, 2)
    # Final state off: the only Art call is the verified off; On never set it.
    assert client.async_set_artmode.await_args_list == [((False,), {"verify": True})]
    assert runtime.art_on_task is None


async def test_the_set_artmode_action_off_cancels_a_running_on_sequence(hass):
    from types import SimpleNamespace

    from custom_components.samsung_frame_art_director import async_setup

    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    entry, client = _blocked_on(hass)
    runtime = entry.runtime_data
    on = asyncio.create_task(art_mode_on.async_entity_set_art_mode(hass, entry, client, True))
    await asyncio.sleep(0.05)
    sequence = runtime.art_on_task
    target = SimpleNamespace(runtime=runtime, entry=entry)
    with patch(f"{PKG}.async_resolve_action_targets", AsyncMock(return_value=[target])):
        await hass.services.async_call(
            "samsung_frame_art_director", "set_artmode", {"enabled": False}, blocking=True
        )
    assert sequence.cancelled()
    with pytest.raises(TvResetError, match="cancelled by Art Mode off"):
        await asyncio.wait_for(on, 2)
    assert client.async_set_artmode.await_args_list == [((False,), {"verify": True})]


async def test_reset_still_reports_the_reset(hass):
    entry, client = _blocked_on(hass)
    on = asyncio.create_task(art_mode_on.async_entity_set_art_mode(hass, entry, client, True))
    await asyncio.sleep(0.05)
    art_mode_on.abort_art_mode_on(entry.runtime_data)
    with pytest.raises(TvResetError, match="Reset TV connection"):
        await asyncio.wait_for(on, 2)


# -- the set_artmode action uses it -------------------------------------------


async def test_the_action_retries_an_awake_tv_in_tv_mode(hass, clock):
    from custom_components.samsung_frame_art_director import async_setup

    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    client = _tv(clock, awake_at=0, art_at=8)
    kick = MagicMock()
    target = SimpleNamespace(
        runtime=SimpleNamespace(client=client, kick_tv_connect=kick),
        entry=SimpleNamespace(options={}),
    )
    with patch(f"{PKG}.async_resolve_action_targets", AsyncMock(return_value=[target])):
        await hass.services.async_call(
            "samsung_frame_art_director", "set_artmode", {"enabled": True}, blocking=True
        )
    assert client.set_times[-1] >= 8
    kick.assert_called()
