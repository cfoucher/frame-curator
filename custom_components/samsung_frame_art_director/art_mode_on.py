"""Art Mode on, waking the TV first when needed (2.1.1).

Used by the Art Mode switch and the set_artmode action (enabled: true).

1. **Wake.** One REST wake-gate probe (``client.async_tv_awake``: REST answers
   and reports PowerState on; no websocket, no Art lock). An awake TV skips
   the wake. Otherwise, with Wake-on-LAN configured, the packet goes out, the
   connect loop is kicked, and the TV has ``WAKE_ANSWER_SECONDS`` to report
   itself on through the same gate and then finish the handshake (the
   connect loop's readiness). No answer: :class:`WakeNotAnsweredError`.
2. **Art Mode, verified, with retries.** ``async_apply_artmode(verify=True)``
   reads the status back. A TV that has just woken can answer REST before its
   Art channel takes commands, and a TV in normal TV mode may not switch at
   the first try, so a failed attempt is retried every
   ``ART_ON_RETRY_INTERVAL`` seconds for up to ``ART_ON_RETRY_SECONDS``. Each
   attempt takes the Art lock and releases it; the lock is never held while
   waiting. A reset (Reset TV connection, unload) stops the retries at once.
   The POWER key is never used here: the TV has just reported PowerState on,
   and KEY_POWER on a TV in TV mode toggles it. Only a TV that is not awake
   with no Wake-on-LAN (standby) gets one attempt that may use it.

Both phases also have a hard bound (the phase plus ``HARD_BOUND_GRACE``): a
call that is stuck in flight, or waiting for an Art lock held by a stuck call,
is cancelled, which aborts its TV I/O. The worst case is therefore about
(60 + 20) + (45 + 20) = 145 s. The caller waits for the result, so it can
report a failure.

One sequence runs per frame (``runtime.art_on_task``): the switch and
set_artmode join a running one instead of starting another, and Reset TV
connection cancels it for every caller.
"""

from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections.abc import Callable

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .api import TV_ASLEEP_MESSAGE, TvAsleepError, TvResetError
from .tv_entity import tv_ready

_LOGGER = logging.getLogger(__name__)

WAKE_ANSWER_SECONDS = 60
WAKE_POLL_SECONDS = 2
WAKE_REKICK_SECONDS = 10
ART_ON_RETRY_SECONDS = 45
ART_ON_RETRY_INTERVAL = 4
HARD_BOUND_GRACE = 20

AWAKE = "awake"  # answered the first probe: no wake needed
WOKE = "woke"  # Wake-on-LAN sent and the TV answered
ASLEEP = "asleep"  # not answering, and no Wake-on-LAN to send

# Patched by the tests (virtual time).
_now = time.monotonic
_sleep = asyncio.sleep


class WakeNotAnsweredError(TvAsleepError):
    """Wake-on-LAN went out and the TV did not answer in time."""

    def __init__(self, seconds: float) -> None:
        super().__init__(
            f"Sent Wake-on-LAN; the TV did not answer within {seconds:g} s. {TV_ASLEEP_MESSAGE}"
        )


class ArtModeNotEnteredError(HomeAssistantError):
    """The TV answered, but Art Mode did not stick within the retries."""


async def async_wake_tv(hass: HomeAssistant, opts, client, kick: Callable[[], None]) -> str:
    """Wake the TV when it is not awake; see the module docstring."""
    from . import async_send_wake_on_lan  # the integration's WoL sender

    if await client.async_tv_awake():
        kick()  # a no-op once the handshake is done
        return AWAKE
    sent = await async_send_wake_on_lan(hass, opts, client)
    kick()
    if not sent:
        return ASLEEP
    _LOGGER.debug("Art Mode on: sent Wake-on-LAN to %s; waiting for it", client.host)
    deadline = _now() + WAKE_ANSWER_SECONDS
    kicked = _now()
    awake = False
    try:
        async with asyncio.timeout(WAKE_ANSWER_SECONDS + HARD_BOUND_GRACE):
            while _now() < deadline:
                if not awake and await client.async_tv_awake():
                    awake = True
                    kicked = _now()
                    kick()  # the connect loop runs its handshake now
                if awake and tv_ready(client):
                    _LOGGER.debug("Art Mode on: %s answered after Wake-on-LAN", client.host)
                    return WOKE
                if _now() - kicked >= WAKE_REKICK_SECONDS:
                    # An attempt that gave up before the TV woke backs off.
                    kicked = _now()
                    kick()
                await _sleep(WAKE_POLL_SECONDS)
    except TimeoutError:
        pass
    raise WakeNotAnsweredError(WAKE_ANSWER_SECONDS)


async def async_art_mode_on_with_retries(hass: HomeAssistant, opts, client, *, woke: bool) -> None:
    """Turn Art Mode on, verified, retrying; see the module docstring."""
    from . import art_mode_error, async_apply_artmode

    deadline = _now() + ART_ON_RETRY_SECONDS
    last: BaseException | None = None
    answered = False
    attempt = 0
    try:
        async with asyncio.timeout(ART_ON_RETRY_SECONDS + HARD_BOUND_GRACE):
            while True:
                try:
                    await async_apply_artmode(
                        hass,
                        opts,
                        client,
                        True,
                        verify=True,
                        send_wol=False,
                        # Never the POWER key here: the TV has just reported
                        # PowerState on (awake or woken), and KEY_POWER on a TV
                        # in TV mode toggles it (review fix).
                        power_key=False,
                    )
                except TvResetError:
                    raise  # the stuck-call recovery stopped it: no retry
                except TvAsleepError as err:
                    last = err
                except HomeAssistantError as err:  # answered, did not switch
                    last = err
                    answered = True
                except (TimeoutError, ConnectionError, OSError) as err:
                    last = err
                except Exception as err:  # noqa: BLE001 - not a TV state: no retry
                    raise art_mode_error(err, True) from err
                else:
                    if attempt:
                        _LOGGER.debug(
                            "Art Mode on: %s entered Art Mode at attempt %s",
                            client.host,
                            attempt + 1,
                        )
                    return
                attempt += 1
                _LOGGER.debug(
                    "Art Mode on: attempt %s on %s failed: %r", attempt, client.host, last
                )
                if _now() + ART_ON_RETRY_INTERVAL > deadline:
                    break
                await _sleep(ART_ON_RETRY_INTERVAL)
    except TimeoutError:
        _LOGGER.debug("Art Mode on: %s: the retries hit their hard bound", client.host)
    if woke:
        raise ArtModeNotEnteredError(
            f"Woke the TV but it did not enter Art Mode within {ART_ON_RETRY_SECONDS:g} s"
            + (f" ({last})" if last is not None else "")
        ) from last
    if not answered:
        raise TvAsleepError from last
    raise ArtModeNotEnteredError(
        f"The TV did not enter Art Mode within {ART_ON_RETRY_SECONDS:g} s ({last})"
    ) from last


async def _async_sequence(hass: HomeAssistant, opts, client, kick: Callable[[], None]) -> None:
    """Wake the TV if needed, then turn Art Mode on with retries.

    A TV that is not awake with no Wake-on-LAN to send gets one attempt, the
    only one that may use the POWER key (the power-key option can still light
    a TV in standby), not the retries.
    """
    state = await async_wake_tv(hass, opts, client, kick)
    if state == ASLEEP:
        from . import async_apply_artmode

        await async_apply_artmode(hass, opts, client, True, verify=True, send_wol=False)
        return
    await async_art_mode_on_with_retries(hass, opts, client, woke=state == WOKE)


RESET_MESSAGE = "Art Mode on was stopped by Reset TV connection"
OFF_MESSAGE = "Art Mode on was cancelled by Art Mode off"
# Why a sequence was cancelled, for its callers (Reset, or an Art Mode off).
_CANCEL_REASONS: weakref.WeakKeyDictionary[asyncio.Task, str] = weakref.WeakKeyDictionary()


def _retrieve(task: asyncio.Task) -> None:
    """Mark a finished sequence's outcome as seen (its callers may be gone)."""
    if not task.cancelled():
        task.exception()


async def async_turn_art_mode_on(
    hass: HomeAssistant,
    opts,
    client,
    kick: Callable[[], None],
    *,
    runtime=None,
) -> None:
    """Art Mode on: one wake-and-retry sequence per frame at a time.

    With ``runtime`` (the frame's runtime data) a call while a sequence is
    running does not start another (no second Wake-on-LAN, POWER key or Art
    traffic): it waits for the running one and gets its outcome; after a
    success it makes one quick verified apply (power key off). Reset TV
    connection cancels the running sequence (:func:`abort_art_mode_on`), and
    every caller gets :class:`TvResetError`.
    """
    if runtime is None:
        await _async_sequence(hass, opts, client, kick)
        return
    running = getattr(runtime, "art_on_task", None)
    if running is not None and not running.done():
        _LOGGER.debug("Art Mode on: %s: joining the running sequence", client.host)
        await _async_join(running)
        from . import async_apply_artmode

        await async_apply_artmode(
            hass, opts, client, True, verify=True, send_wol=False, power_key=False
        )
        return
    task = hass.async_create_task(
        _async_sequence(hass, opts, client, kick), f"art mode on {client.host}"
    )
    runtime.art_on_task = task

    def _done(finished: asyncio.Task) -> None:
        _retrieve(finished)
        if getattr(runtime, "art_on_task", None) is finished:
            runtime.art_on_task = None

    task.add_done_callback(_done)
    await _async_join(task)


async def _async_join(task: asyncio.Task) -> None:
    """Wait for the shared sequence; a caller's own cancellation leaves it running."""
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        if task.cancelled():
            # Cancelled by abort_art_mode_on (Reset TV connection, or an Art
            # Mode off), not this caller.
            current = asyncio.current_task()
            if current is None or not current.cancelling():
                raise TvResetError(_CANCEL_REASONS.get(task, RESET_MESSAGE)) from None
        raise


def has_wake_path(options) -> bool:
    """Wake-on-LAN (with a MAC) or the power key is configured: On can wake
    the TV, so the Art Mode entities stay available while it sleeps."""
    options = options or {}
    wol = bool(options.get("use_wol_before_on") and options.get("mac_address"))
    return wol or bool(options.get("use_power_key_on_off"))


async def async_entity_set_art_mode(hass: HomeAssistant, entry, client, enabled: bool) -> None:
    """Art Mode on or off for an entity (the Art Mode switch and, since 2.1.5,
    the media player): one path, one sequence per frame, the same errors.

    On runs :func:`async_turn_art_mode_on` (wake, wait, verified retries),
    shared with set_artmode through ``runtime.art_on_task``. Off is one
    verified ``set_artmode(False)``. Before the handshake only On with a
    wake path is tried; anything else is the asleep error.
    """
    from . import art_mode_error, async_apply_artmode

    runtime = entry.runtime_data
    if not enabled:
        # 2.1.5 review: an On still running (waking, retrying) would turn Art
        # Mode back on after this Off. Cancel it first, even for a TV that is
        # asleep; its callers get "cancelled by Art Mode off".
        await async_cancel_art_mode_on(runtime, OFF_MESSAGE)
    if not tv_ready(client) and not (enabled and has_wake_path(entry.options)):
        raise TvAsleepError

    def _kick() -> None:
        kick = getattr(runtime, "kick_tv_connect", None)
        if callable(kick):
            kick()

    try:
        if enabled:
            await async_turn_art_mode_on(hass, entry.options, client, _kick, runtime=runtime)
        else:
            await async_apply_artmode(hass, entry.options, client, False, verify=True)
    except Exception as err:  # noqa: BLE001
        error = art_mode_error(err, enabled)
        if error is err:
            raise
        raise error from err


def abort_art_mode_on(runtime, reason: str = RESET_MESSAGE) -> bool:
    """Cancel the frame's running Art Mode on sequence; True when one ran.

    Used by Reset TV connection, unload and (2.1.5) every Art Mode off.
    Cancelling aborts an in-flight TV call (its worker's I/O) and ends the
    waits; the Art lock is released by its holder's ``async with``. Every
    caller of the sequence gets :class:`TvResetError` with ``reason``.
    """
    task = getattr(runtime, "art_on_task", None)
    if task is None or task.done():
        return False
    _CANCEL_REASONS[task] = reason
    task.cancel()
    return True


async def async_cancel_art_mode_on(runtime, reason: str = OFF_MESSAGE) -> None:
    """Cancel a running On sequence and wait (bounded) until it has stopped,
    so nothing it was doing can land after the caller's Art Mode off."""
    task = getattr(runtime, "art_on_task", None)
    if not abort_art_mode_on(runtime, reason):
        return
    await asyncio.wait({task}, timeout=HARD_BOUND_GRACE)
