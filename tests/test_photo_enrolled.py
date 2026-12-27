"""The new photo message on an enrolled primary with the Frame runtime."""

from custom_components.frame_curator.alert_sender import ALERT_SENDER_KEY, PHOTOS_TITLE
from custom_components.frame_curator.const import CONF_NOTIFY_ACTIONS, CONF_NOTIFY_PHOTOS, DOMAIN
from tests import test_enrolled_frame_runtime as enrolled
from tests.test_alert_sender import PHONE, Phone
from tests.test_photo_events import _counts_after_the_wait, _fake_clock

enrolled_fixture = enrolled.enrolled_fixture
synthetic = enrolled.synthetic
pytestmark = enrolled.pytestmark


def _reply(revision, *names):
    rows = [{"name": name, "tags": "blue", "revision": revision, "file_size": 1, "sha256": None} for name in names]
    return {"epoch": "synthetic", "revision": revision, "full": False, "rows": rows, "deleted": []}


async def test_enrolled_frame_runtime_sends_the_photo_message(hass, enrolled_fixture, synthetic, aioclient_mock):
    await hass.config.async_set_time_zone("Europe/Berlin")
    _storage, entry, _store = enrolled._enable(hass, enrolled_fixture)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_NOTIFY_ACTIONS: [PHONE], CONF_NOTIFY_PHOTOS: True},
    )
    aioclient_mock.get(f"{enrolled.SOURCE}/library", json=_reply(1, "art.png"))
    phone = Phone(hass)
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    _fake_clock(hass)
    runtime = enrolled._start_sync(entry)
    assert (await runtime.sync.run()).items == 1  # the first import is not new
    assert hass.data[DOMAIN][ALERT_SENDER_KEY]._photos is None

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{enrolled.SOURCE}/library", json=_reply(2, "known.png"))
    assert (await runtime.sync.run()).items == 2
    await hass.async_block_till_done(wait_background_tasks=True)

    assert await _counts_after_the_wait(hass, phone) == ["1"]
    assert [call["title"] for call in phone.calls] == [PHOTOS_TITLE]
