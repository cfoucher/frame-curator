"""The Art Mode settings are read again when the TV or Art Mode comes back.

These tests run the real client, poll and entities against a fake TV SDK that
records every request, so they also prove what is never sent.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.helpers.entity_platform import EntityPlatform

from custom_components.frame_curator import api, number, select, switch, tv_entity
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.const import CONF_ENABLE_ART_SETTINGS, DOMAIN
from custom_components.frame_curator.media_player import ensure_art_coordinator
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from tests.ha_helpers import MockConfigEntry

START = {
    "brightness": "5",
    "color_temperature": "0",
    "motion_sensitivity": "2",
    "motion_timer": "120",
    "brightness_sensor_setting": "off",
}
CHANGED = {
    "brightness": "7",
    "color_temperature": "-2",
    "motion_sensitivity": "3",
    "motion_timer": "240",
    "brightness_sensor_setting": "on",
}
TIMER = "select.motion_timer"


class FakeFrame:
    """The TV: its state, and every settings read and other call it received."""

    def __init__(self) -> None:
        self.reachable = True
        self.art = "on"
        self.settings = dict(START)
        self.broken: set[str] = set()
        self.reads: list[str] = []
        self.polls = 0
        self.other: list[tuple] = []
        self.power_probes = 0
        self.busy = 0
        self.overlap = False
        self.on_read = None

    def request(self, answer):
        """Answer one request; requests must never overlap."""
        self.busy += 1
        self.overlap |= self.busy > 1
        try:
            if not self.reachable:
                raise ConnectionError("no route to host")
            return answer()
        finally:
            self.busy -= 1

    def read(self, name):
        self.reads.append(name)  # the attempt, also on a TV that is gone

        def _answer():
            value = self.settings[name]
            if self.on_read is not None:
                self.on_read(name)
            if name in self.broken:
                raise ConnectionError("socket dropped")
            return value

        return self.request(_answer)

    def sdk(self):
        frame = self

        class FakeArt:
            def get_artmode(self):
                frame.polls += 1
                return frame.request(lambda: frame.art)

            def get_current(self):
                return frame.request(lambda: {"content_id": "MY_F0001"})

            def get_brightness(self):
                return frame.read("brightness")

            def get_color_temperature(self):
                return frame.read("color_temperature")

            def get_artmode_settings(self, setting):
                return {"item": setting, "value": frame.read(setting)}

            def set_motion_timer(self, value):
                frame.other.append(("set_motion_timer", value))
                return frame.request(lambda: frame.settings.update(motion_timer=value) or {})

            def close(self):
                return None

            def __getattr__(self, name):
                if name.startswith("_") or name in ("token", "token_file", "port"):
                    raise AttributeError(name)
                return lambda *args, **_kwargs: frame.other.append((name, *args))

        class FakeTV:
            token = None

            def __init__(self, *_args, **_kwargs):
                return None

            def art(self):
                return FakeArt()

            def rest_device_info(self):
                # A failing poll asks REST whether the TV is awake. It reads only.
                frame.power_probes += 1
                if not frame.reachable:
                    raise ConnectionError("no route to host")
                return {"device": {"PowerState": "on"}}

            def close(self):
                return None

            def __getattr__(self, name):
                if name.startswith("_"):
                    raise AttributeError(name)
                return lambda *args, **_kwargs: frame.other.append((name, *args))

        return SimpleNamespace(SamsungTVWS=FakeTV)


class Setup:
    """One loaded frame entry with its setting entities, after startup."""

    def __init__(self, hass, tv, entry, clock) -> None:
        self.hass, self.tv, self.entry, self.clock = hass, tv, entry, clock
        self.client = entry.runtime_data.client
        self.coordinator = entry.runtime_data.coordinator
        self.entities = {}

    async def poll(self, *, after: float = 30) -> None:
        self.clock.now += after
        await self.coordinator.async_refresh()
        await self.hass.async_block_till_done(wait_background_tasks=True)

    async def outage(self) -> None:
        self.tv.reachable = False
        await self.poll()
        await self.poll()
        assert self.coordinator.last_update_success is False

    def shown(self) -> dict:
        return {key: entity.state for key, entity in self.entities.items()}


SHOWN_START = {
    "art_brightness": 5,
    "art_color_temp": 0,
    "motion_sensitivity": 2,
    "motion_timer": "120",
    "brightness_sensor": "off",
}
SHOWN_CHANGED = {
    "art_brightness": 7,
    "art_color_temp": -2,
    "motion_sensitivity": 3,
    "motion_timer": "240",
    "brightness_sensor": "on",
}


async def _start(hass, tv, clock, options=None) -> Setup:
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options=options or {})
    entry.add_to_hass(hass)
    client = SamsungFrameClient(hass, "frame.local", token="SAVED", port=8002)
    client._tv_ready = True
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    ensure_art_coordinator(hass, entry)
    setup = Setup(hass, tv, entry, clock)
    for module in (number, select, switch):
        add = MagicMock()
        await module.async_setup_entry(hass, entry, add)
        platform = EntityPlatform(
            hass=hass,
            logger=logging.getLogger(__name__),
            domain=module.__name__.rpartition(".")[2],
            platform_name=DOMAIN,
            platform=None,
            scan_interval=timedelta(seconds=30),
            entity_namespace=None,
        )
        for entity in add.call_args.args[0]:
            suffix = entity.unique_id.removeprefix(f"{entry.entry_id}_")
            if suffix not in SHOWN_START:
                continue
            entity.entity_id = f"{platform.domain}.{suffix}"
            await platform.async_add_entities([entity])
            setup.entities[suffix] = entity
    await setup.poll()
    return setup


@pytest.fixture
def clock():
    clock = SimpleNamespace(now=1000.0)
    with patch.object(tv_entity, "monotonic", lambda: clock.now):
        yield clock


@pytest.fixture
def tv():
    frame = FakeFrame()
    with patch.dict(sys.modules, {"samsungtvws": frame.sdk()}):
        yield frame


@pytest.fixture
async def frame(hass, tv, clock):
    setup = await _start(hass, tv, clock)
    assert setup.shown() == SHOWN_START
    assert sorted(tv.reads) == sorted(START), "startup reads each setting once"
    tv.reads.clear()
    yield setup
    await setup.coordinator.async_shutdown()
    assert not tv.overlap, "requests go to the TV one after the other"


async def test_a_tv_that_is_reachable_again_is_read_again(frame, tv):
    await frame.outage()
    assert tv.reads == [], "an unreachable TV gets no settings request"
    tv.settings.update(CHANGED)
    tv.reachable = True
    await frame.poll()
    assert sorted(tv.reads) == sorted(START)
    assert frame.shown() == SHOWN_CHANGED
    assert frame.hass.states.get(TIMER).state == "240"
    assert tv.other == [], "nothing is written, opened or pressed"


async def test_art_mode_that_comes_on_again_is_read_again(frame, tv):
    tv.art = "off"
    await frame.poll()
    tv.settings.update(CHANGED)
    await frame.poll()
    assert tv.reads == [], "a TV that shows television gets no settings request"
    assert frame.shown() == SHOWN_START
    tv.art = "on"
    await frame.poll()
    assert frame.shown() == SHOWN_CHANGED
    assert tv.other == []


async def test_a_tv_that_returns_with_television_waits_for_art_mode(frame, tv):
    await frame.outage()
    tv.settings.update(CHANGED)
    tv.reachable, tv.art = True, "off"
    await frame.poll()
    assert tv.reads == []
    tv.art = "on"
    await frame.poll()
    assert frame.shown() == SHOWN_CHANGED


async def test_steady_polls_and_one_dropped_poll_read_nothing(frame, tv):
    for _ in range(20):
        await frame.poll()
    tv.reachable = False
    await frame.poll()
    assert frame.coordinator.last_update_success is True, "one failure is tolerated"
    tv.reachable = True
    await frame.poll()
    assert tv.reads == []


async def test_a_failed_read_keeps_the_value_and_is_tried_again(frame, tv):
    tv.broken = {"motion_timer"}
    await frame.outage()
    tv.settings.update(CHANGED)
    tv.reachable = True
    await frame.poll()
    assert frame.shown() == {**SHOWN_CHANGED, "motion_timer": "120"}
    assert frame.client.is_connected is True
    assert frame.coordinator.last_update_success is True
    assert all(entity.available for entity in frame.entities.values())
    tv.reads.clear()
    tv.broken = set()
    await frame.poll()
    assert tv.reads == [], "not before the minimum interval"
    await frame.poll(after=tv_entity.SETTINGS_REREAD_SECONDS)
    assert tv.reads == ["motion_timer"], "only the missed setting"
    assert frame.shown() == SHOWN_CHANGED


async def test_a_setting_the_tv_never_answered_is_not_retried(hass, tv, clock):
    tv.broken = {"motion_sensitivity"}
    setup = await _start(hass, tv, clock)
    assert setup.shown()["motion_sensitivity"] is None
    tv.reads.clear()
    tv.art = "off"
    await setup.poll()
    tv.art = "on"
    for _ in range(10):
        await setup.poll(after=tv_entity.SETTINGS_REREAD_SECONDS)
    assert tv.reads.count("motion_sensitivity") == 1
    await setup.coordinator.async_shutdown()


async def _return_to_art_mode(frame, tv) -> None:
    tv.art = "off"
    await frame.poll(after=tv_entity.SETTINGS_REREAD_SECONDS)
    tv.art = "on"
    await frame.poll()


@pytest.mark.parametrize("answer", ["garbage", "", {"x": 1}, [1]])
async def test_a_strange_answer_keeps_the_value(frame, tv, answer):
    tv.settings.update(CHANGED)
    await _return_to_art_mode(frame, tv)
    assert frame.shown() == SHOWN_CHANGED
    tv.settings.update(dict.fromkeys(START, answer))
    await _return_to_art_mode(frame, tv)
    assert frame.shown() == SHOWN_CHANGED


@pytest.mark.parametrize(
    ("answer", "shown"),
    [*((on, "on") for on in ("on", "ON", "1", 1, "true", True)), *((off, "off") for off in ("off", "OFF", "0", 0, "false", False))],
)
async def test_every_form_of_on_and_off_is_understood_at_startup(hass, tv, clock, answer, shown):
    tv.settings.update(brightness_sensor_setting=answer, motion_timer="off")
    setup = await _start(hass, tv, clock)
    assert setup.shown() == {**SHOWN_START, "brightness_sensor": shown, "motion_timer": "off"}
    await setup.coordinator.async_shutdown()


async def test_a_setting_that_stops_answering_is_tried_three_times_per_return(frame, tv):
    tv.broken = {"color_temperature"}
    for _ in range(2):  # each return starts a new count
        tv.reads.clear()
        await _return_to_art_mode(frame, tv)
        for _ in range(180):  # six hours
            await frame.poll(after=tv_entity.SETTINGS_REREAD_SECONDS)
        assert sorted(tv.reads) == sorted([*START, "color_temperature", "color_temperature"])
    assert frame.shown() == SHOWN_START


async def test_a_flapping_tv_is_not_flooded(frame, tv):
    """Art Mode changes at every poll, a few seconds apart."""
    for _ in range(20):
        tv.art = "off"
        await frame.poll(after=2)
        tv.art = "on"
        await frame.poll(after=2)
    assert len(tv.reads) == len(START), "80 seconds: one round"
    tv.settings.update(CHANGED)
    tv.art = "off"
    await frame.poll(after=2)
    tv.art = "on"
    await frame.poll(after=2)
    assert frame.shown() == SHOWN_START
    # The round that the interval held back still runs, without a new change.
    await frame.poll(after=tv_entity.SETTINGS_REREAD_SECONDS)
    assert frame.shown() == SHOWN_CHANGED


async def test_the_round_stops_when_the_tv_goes_away(frame, tv):
    """Later settings wait for the next return instead of hitting a dead TV."""
    release = threading.Event()
    started = threading.Event()

    def _block(_name):
        started.set()
        release.wait(5)

    await frame.outage()
    tv.reachable = True
    tv.on_read = _block
    frame.clock.now += 30
    await frame.coordinator.async_refresh()
    await asyncio.to_thread(started.wait, 5)
    # The next poll is queued behind the first read and then fails.
    poll = asyncio.create_task(frame.coordinator.async_refresh())
    await asyncio.sleep(0.02)
    tv.reachable = False
    release.set()
    await poll
    await frame.hass.async_block_till_done(wait_background_tasks=True)
    assert len(tv.reads) == 2, "the read that was already queued, and no more"
    tv.on_read = None
    tv.settings.update(CHANGED)
    tv.reachable = True
    await frame.poll(after=tv_entity.SETTINGS_REREAD_SECONDS)
    assert {**frame.shown(), "art_brightness": 7} == SHOWN_CHANGED


class BlockedRead:
    """The first settings read hangs in its thread until ``release``."""

    def __init__(self, tv) -> None:
        self._started, self._release = threading.Event(), threading.Event()
        tv.on_read = self._block

    def _block(self, _name) -> None:
        self._started.set()
        self._release.wait(5)

    async def started(self) -> None:
        assert await asyncio.to_thread(self._started.wait, 5)

    def release(self) -> None:
        self._release.set()


async def _poll_behind_a_blocked_read(frame, tv, *, art: str) -> None:
    """Start a round, and let a poll with ``art`` answer before its second read."""
    tv.art = "off"
    await frame.poll()
    tv.art = "on"
    blocked = BlockedRead(tv)
    frame.clock.now += 30
    await frame.coordinator.async_refresh()
    await blocked.started()
    frame.clock.now += tv_entity.SETTINGS_REREAD_SECONDS
    tv.art = art
    poll = asyncio.create_task(frame.coordinator.async_refresh())
    await asyncio.sleep(0.02)
    blocked.release()
    await poll
    await frame.hass.async_block_till_done(wait_background_tasks=True)


async def test_a_slow_round_is_not_joined_by_a_second_one(frame, tv):
    await _poll_behind_a_blocked_read(frame, tv, art="on")
    assert sorted(tv.reads) == sorted(START)


async def test_a_read_that_art_mode_off_overtook_is_repeated_at_the_return(frame, tv):
    """The user may be in the TV's menu then, so that answer is not the last word."""
    await _poll_behind_a_blocked_read(frame, tv, art="off")
    assert tv.reads == ["brightness", "color_temperature"]
    tv.settings.update(CHANGED)
    tv.art = "on"  # no second poll with Art Mode off: that alone would repeat every read
    await frame.poll(after=tv_entity.SETTINGS_REREAD_SECONDS)
    assert frame.shown() == SHOWN_CHANGED


async def test_unload_ends_a_round_with_a_blocked_read(frame, tv):
    await frame.outage()
    tv.reachable = True
    blocked = BlockedRead(tv)
    await frame.coordinator.async_refresh()
    await blocked.started()
    task = frame.entry.runtime_data.tv_settings._task
    assert not task.done()
    with patch.object(api, "ABORT_DRAIN_SECONDS", 0.05):
        # What Home Assistant runs after the integration's own unload.
        await asyncio.wait_for(frame.entry._async_process_on_unload(frame.hass), 3)
    try:
        assert task.cancelled()
        assert tv.reads == ["brightness"]
    finally:
        blocked.release()


async def test_a_poll_without_an_art_mode_status_decides_nothing(frame, tv):
    tv.art = None
    await frame.poll()
    tv.art = "on"
    await frame.poll()
    assert tv.reads == [], "no status is not Art Mode off"
    await frame.outage()
    tv.reachable, tv.art = True, None
    await frame.poll()
    assert tv.reads == [], "no status is not Art Mode on"
    tv.art = "on"
    await frame.poll()
    assert sorted(tv.reads) == sorted(START)


async def test_a_value_set_in_home_assistant_during_the_read_wins(frame, tv):
    """The user's write waits for the read on the lock, and stays."""
    release = threading.Event()
    started = threading.Event()

    def _block(name):
        if name == "motion_timer":
            started.set()
            release.wait(5)

    tv.on_read = _block
    tv.settings["motion_timer"] = "240"
    await frame.outage()
    tv.reachable = True
    await frame.coordinator.async_refresh()
    await asyncio.to_thread(started.wait, 5)
    write = asyncio.create_task(frame.entities["motion_timer"].async_select_option("60"))
    await asyncio.sleep(0.02)
    release.set()
    await write
    await frame.hass.async_block_till_done(wait_background_tasks=True)
    assert frame.shown()["motion_timer"] == "60"
    assert tv.settings["motion_timer"] == "60"
    assert tv.other == [("set_motion_timer", "60")], "only the user's own write"


async def test_an_older_answer_never_replaces_a_newer_user_value(frame):
    """The TV can report the old value for a moment after it accepted a new one."""
    entity = frame.entities["motion_timer"]
    answer = asyncio.get_running_loop().create_future()

    async def _late(_setting):
        return await answer

    with patch.object(frame.client, "async_get_artmode_setting", _late):
        reading = asyncio.create_task(entity._async_tv_connected())
        await asyncio.sleep(0)
        await entity.async_select_option("60")
        answer.set_result("240")
        await reading
    assert entity.state == "60"


async def test_an_unlisted_timer_value_is_unknown_not_the_old_value(frame, tv):
    tv.settings["motion_timer"] = "10"
    tv.art = "off"
    await frame.poll()
    tv.art = "on"
    await frame.poll()
    assert frame.shown()["motion_timer"] is None


async def test_a_removed_entity_is_not_read(frame, tv):
    entity = frame.entities.pop("motion_timer")
    await entity.async_remove(force_remove=True)
    tv.art = "off"
    await frame.poll()
    tv.art = "on"
    await frame.poll()
    assert sorted(tv.reads) == sorted(set(START) - {"motion_timer"})


async def test_without_setting_entities_nothing_is_read(hass, tv, clock):
    setup = await _start(hass, tv, clock, {CONF_ENABLE_ART_SETTINGS: False})
    tv.art = "off"
    await setup.poll()
    tv.art = "on"
    await setup.poll()
    assert tv.reads == []
    await setup.coordinator.async_shutdown()
