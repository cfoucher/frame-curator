"""2.1.1: set_artmode reports a TV that did not answer or did not switch.

``SamsungFrameClient.async_set_artmode(enabled, verify=True)`` raises; the
default stays silent for the internal callers (the media player).
``async_apply_artmode(..., verify=True)`` passes it on, and the set_artmode
action raises a HomeAssistantError.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.frame_curator import api, async_apply_artmode
from custom_components.frame_curator.api import (
    TV_ASLEEP_MESSAGE,
    SamsungFrameClient,
    TvAsleepError,
)

PKG = "custom_components.frame_curator"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """The verification loop sleeps 2 s between reads."""
    import time

    monkeypatch.setattr(time, "sleep", lambda _s: None)


def _client(hass, art):
    client = SamsungFrameClient(hass, "frame.local", "REMOTE")
    tv = SimpleNamespace(art=lambda: art, close=lambda: None)
    return client, patch.object(client, "_make_tv", return_value=tv)


def _art(statuses):
    """An Art channel whose get_artmode returns ``statuses`` in turn (the
    first read is the pre-check), the last one repeating."""
    art = MagicMock()
    seq = list(statuses)

    def _get():
        value = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(value, BaseException):
            raise value
        return value

    art.get_artmode.side_effect = _get
    art.get_current.return_value = {"content_id": "MY_A"}
    return art


async def test_verify_raises_when_the_tv_stays_off(hass):
    art = _art(["off"])
    client, make = _client(hass, art)
    with make, pytest.raises(HomeAssistantError, match="Art Mode is still off"):
        await client.async_set_artmode(True, verify=True)
    art.set_artmode.assert_called_once_with(True)


async def test_verify_passes_when_the_tv_switches(hass):
    art = _art(["off", "off", "on"])
    client, make = _client(hass, art)
    with make:
        await client.async_set_artmode(True, verify=True)


async def test_verify_skips_a_tv_already_in_the_state(hass):
    art = _art(["on"])
    client, make = _client(hass, art)
    with make:
        await client.async_set_artmode(True, verify=True)
    art.set_artmode.assert_not_called()


async def test_verify_reports_a_tv_that_never_answered_as_asleep(hass):
    client = SamsungFrameClient(hass, "frame.local", "REMOTE")
    with (
        patch.object(client, "_make_tv", side_effect=OSError("no route")),
        pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE),
    ):
        await client.async_set_artmode(True, verify=True)


async def test_verify_reports_an_art_channel_that_never_answered_as_asleep(hass):
    art = _art([ConnectionError("refused")])
    art.get_current.side_effect = ConnectionError("refused")
    art.available.side_effect = ConnectionError("refused")
    art.set_artmode.side_effect = ConnectionError("refused")
    client, make = _client(hass, art)
    with make, pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE):
        await client.async_set_artmode(True, verify=True)


async def test_verify_reports_a_timeout_as_asleep(hass):
    client = SamsungFrameClient(hass, "frame.local", "REMOTE")
    with (
        patch.object(client, "_async_get_artmode_status_locked", AsyncMock(return_value=None)),
        patch.object(client, "_async_run_blocking_contained", AsyncMock(side_effect=TimeoutError("t"))),
        pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE),
    ):
        await client.async_set_artmode(True, verify=True)


async def test_a_reset_during_verify_is_reported_as_a_reset(hass):
    client = SamsungFrameClient(hass, "frame.local", "REMOTE")
    with (
        patch.object(client, "_async_get_artmode_status_locked", AsyncMock(return_value=None)),
        patch.object(
            client,
            "_async_run_blocking_contained",
            AsyncMock(side_effect=api.TvOperationAborted("aborted")),
        ),
        pytest.raises(api.TvResetError, match="reset"),
    ):
        await client.async_set_artmode(True, verify=True)


async def test_without_verify_the_old_silent_behaviour_is_kept(hass):
    art = _art(["off"])
    client, make = _client(hass, art)
    with make:
        await client.async_set_artmode(True)  # no raise: the media player's path


# -- async_apply_artmode -----------------------------------------------------


@pytest.fixture(autouse=True)
def short_retries():
    from custom_components.frame_curator import art_mode_on

    with (
        patch.object(art_mode_on, "ART_ON_RETRY_SECONDS", 0.05),
        patch.object(art_mode_on, "ART_ON_RETRY_INTERVAL", 0.01),
    ):
        yield


def _mock_client():
    client = MagicMock()
    client.host = "192.168.1.50"
    client.tv_ready = True
    client.async_tv_awake = AsyncMock(return_value=True)
    client.async_set_artmode = AsyncMock()
    client.async_get_artmode_status = AsyncMock(return_value="on")
    client.async_send_key = AsyncMock()
    return client


async def test_apply_passes_verify_on(hass):
    client = _mock_client()
    await async_apply_artmode(hass, {}, client, True, verify=True)
    client.async_set_artmode.assert_awaited_once_with(True, verify=True)


async def test_apply_without_verify_is_unchanged(hass):
    client = _mock_client()
    await async_apply_artmode(hass, {}, client, True)
    client.async_set_artmode.assert_awaited_once_with(True)


async def test_apply_can_skip_the_wake_on_lan_already_sent(hass):
    client = _mock_client()
    opts = {"use_wol_before_on": True, "mac_address": "aa:bb:cc:dd:ee:ff"}
    wol = AsyncMock(return_value=True)
    with patch(f"{PKG}.async_send_wake_on_lan", wol, create=True):
        await async_apply_artmode(hass, opts, client, True, verify=True, send_wol=False)
        wol.assert_not_awaited()
        await async_apply_artmode(hass, opts, client, True, verify=True)
        wol.assert_awaited_once()


async def test_send_wake_on_lan_sends_the_packet_to_the_subnet_broadcast(hass):
    from custom_components.frame_curator import async_send_wake_on_lan

    client = _mock_client()
    opts = {"use_wol_before_on": True, "mac_address": "aa:bb:cc:dd:ee:ff"}
    with (
        patch(f"{PKG}._send_magic_packet") as send,
        patch(f"{PKG}.asyncio.sleep", AsyncMock()),
    ):
        assert await async_send_wake_on_lan(hass, opts, client) is True
        assert await async_send_wake_on_lan(hass, {}, client) is False
    send.assert_called_once_with("aa:bb:cc:dd:ee:ff", ["192.168.1.255"])


async def test_apply_power_key_verifies_the_reasserted_art_mode(hass):
    client = _mock_client()
    client.async_get_artmode_status.return_value = "off"
    with patch(f"{PKG}.asyncio.sleep", AsyncMock()):
        await async_apply_artmode(hass, {"use_power_key_on_off": True}, client, True, verify=True)
    assert client.async_set_artmode.await_args_list == [call(True), call(True, verify=True)]
    client.async_send_key.assert_awaited_once_with("KEY_POWER")


async def test_apply_power_key_can_be_skipped_on_a_retry(hass):
    client = _mock_client()
    client.async_get_artmode_status.return_value = "off"
    await async_apply_artmode(
        hass, {"use_power_key_on_off": True}, client, True, verify=True, power_key=False
    )
    client.async_set_artmode.assert_awaited_once_with(True, verify=True)
    client.async_send_key.assert_not_awaited()


async def test_apply_power_key_reports_a_tv_that_did_not_answer(hass):
    client = _mock_client()
    client.async_get_artmode_status.return_value = None
    with pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE):
        await async_apply_artmode(hass, {"use_power_key_on_off": True}, client, True, verify=True)
    client.async_send_key.assert_not_awaited()


# -- the set_artmode action ----------------------------------------------------


async def _call_action(hass, client, enabled=True, options=None):
    from custom_components.frame_curator import async_setup

    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    kick = MagicMock()
    target = SimpleNamespace(
        runtime=SimpleNamespace(client=client, kick_tv_connect=kick),
        entry=SimpleNamespace(options=options or {}),
    )
    with patch(f"{PKG}.async_resolve_action_targets", AsyncMock(return_value=[target])):
        try:
            await hass.services.async_call(
                "frame_curator", "set_artmode", {"enabled": enabled}, blocking=True
            )
        finally:
            kick.assert_called_once()


async def test_the_action_asks_for_a_verified_result(hass):
    client = _mock_client()
    await _call_action(hass, client)
    client.async_set_artmode.assert_awaited_once_with(True, verify=True)


async def test_the_action_joins_the_frames_single_sequence(hass):
    """Review fix: set_artmode(true) shares the switch's sequence per client."""
    from custom_components.frame_curator import art_mode_on, async_setup

    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    runtime = SimpleNamespace(client=_mock_client(), kick_tv_connect=MagicMock())
    target = SimpleNamespace(runtime=runtime, entry=SimpleNamespace(options={}))
    sequence = AsyncMock()
    with (
        patch(f"{PKG}.async_resolve_action_targets", AsyncMock(return_value=[target])),
        patch.object(art_mode_on, "async_turn_art_mode_on", sequence),
    ):
        await hass.services.async_call(
            "frame_curator", "set_artmode", {"enabled": True}, blocking=True
        )
    assert sequence.await_args.kwargs["runtime"] is runtime


async def test_the_action_raises_the_asleep_message(hass):
    client = _mock_client()
    client.async_set_artmode.side_effect = TvAsleepError()
    with pytest.raises(HomeAssistantError, match=TV_ASLEEP_MESSAGE):
        await _call_action(hass, client)


async def test_the_action_raises_when_art_mode_did_not_switch(hass):
    client = _mock_client()
    client.async_set_artmode.side_effect = HomeAssistantError("Art Mode is still off on frame.local")
    with pytest.raises(HomeAssistantError, match="Art Mode is still off"):
        await _call_action(hass, client)


async def test_the_action_reports_an_unexpected_error_clearly(hass):
    client = _mock_client()
    client.async_set_artmode.side_effect = RuntimeError("boom")
    with pytest.raises(HomeAssistantError, match="Could not turn Art Mode on: boom"):
        await _call_action(hass, client)
