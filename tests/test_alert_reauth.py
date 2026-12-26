"""The reauthentication Repair of a TV, with a real entry setup and reload."""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component

from custom_components.frame_curator.alert_sender import REAUTH_TITLE
from custom_components.frame_curator.api import AuthenticationRejectedError
from tests import test_alert_sender as helpers
from tests.ha_helpers import MockConfigEntry

PKG = "custom_components.frame_curator"
DOMAIN = "frame_curator"

clock = helpers.clock
senders = helpers.senders
start = helpers.start


def _tv(connect):
    client = MagicMock(name="tv")
    client.host = "frame.local"
    client.token = "SAVED"
    client.tv_ready = False

    async def _connect():
        await connect(client)

    client.async_connect_and_pair = AsyncMock(side_effect=_connect)
    client.async_initialize_database = AsyncMock()
    client.async_disconnect = AsyncMock()
    client.async_reset_connection = AsyncMock()
    client.async_get_state = AsyncMock(return_value={"status": "off"})
    client.async_get_artmode_status = AsyncMock(return_value="off")
    client.async_get_library_data = AsyncMock(return_value={"items": []})
    return client


async def _rejected(client):
    raise AuthenticationRejectedError("rejected")


async def _no_answer(client):
    await asyncio.Event().wait()


async def _accepted(client):
    client.tv_ready = True


async def test_a_reload_with_the_tv_off_does_not_solve_a_reauth(
    hass, clock, start, library_loaded, tmp_path, monkeypatch,
):
    assert await async_setup_component(hass, "http", {})
    hass.config.api = None
    hass.config.config_dir = str(tmp_path)
    monkeypatch.setattr(f"{PKG}.TV_PROBE_SECONDS", 0.05)
    helpers.library(hass)
    frame = MockConfigEntry(
        domain=DOMAIN, version=4, title="Living room", data={"kind": "frame", "host": "frame.local", "token": "SAVED"}
    )
    frame.add_to_hass(hass)
    phone = helpers.Phone(hass)
    sender = await start()

    with patch(f"{PKG}.api.SamsungFrameClient", return_value=_tv(_rejected)):
        assert not await hass.config_entries.async_setup(frame.entry_id)
        await hass.async_block_till_done()
    issue_id = helpers.reauth_id(frame.entry_id)
    assert helpers.ir.async_get(hass).async_get_issue("homeassistant", issue_id) is not None
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=60)
    assert [c["title"] for c in phone.calls] == [REAUTH_TITLE]

    # Somebody reloads it while the TV is off.
    with patch(f"{PKG}.api.SamsungFrameClient", return_value=_tv(_no_answer)):
        assert await hass.config_entries.async_reload(frame.entry_id)
        assert frame.state is ConfigEntryState.LOADED
        assert helpers.ir.async_get(hass).async_get_issue("homeassistant", issue_id) is None
        await sender.async_scan()
        await helpers.scan_after(sender, clock, minutes=20)
        assert [c["title"] for c in phone.calls] == [REAUTH_TITLE]

    # The TV answers and accepts the token; later it sleeps again.
    awake = _tv(_accepted)
    with patch(f"{PKG}.api.SamsungFrameClient", return_value=awake):
        assert await hass.config_entries.async_reload(frame.entry_id)
        await sender.async_scan()
        awake.async_get_state.return_value = {"status": "off"}
        await helpers.scan_after(sender, clock, minutes=16)
        assert [c["title"] for c in phone.calls] == [REAUTH_TITLE, "Solved"]
        assert await hass.config_entries.async_unload(frame.entry_id)
