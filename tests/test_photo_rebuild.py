"""A purged library that Sync library registers again holds no new photos.

The real share API over loopback, the real purge and the real Sync library.
"""

from __future__ import annotations

import pytest
from homeassistant.setup import async_setup_component
from PIL import Image

from custom_components.frame_curator import _library_database_client, library_runtime
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.const import (
    CONF_CLIENT_KEYS,
    CONF_NOTIFY_ACTIONS,
    CONF_NOTIFY_PHOTOS,
    DOMAIN,
)
from custom_components.frame_curator.library_db import prepare_library_database
from custom_components.frame_curator.share_api import SHARE_CONTEXT_KEY, ShareContext
from custom_components.frame_curator.share_auth import keys_to_options, new_key
from custom_components.frame_curator.share_client import ShareClient
from custom_components.frame_curator.sync import LibrarySync

from .test_alert_sender import PHONE, Phone
from .test_library_runtime import _client_entry, _primary
from .test_photo_events import _fake_clock, event_updates  # noqa: F401 - fixture

pytestmark = pytest.mark.no_library


class _Loopback:
    """The share client of the loaded library, set up once the server listens."""

    client: ShareClient

    async def fetch_changes(self, since, epoch, etag):
        return await self.client.fetch_changes(since, epoch, etag)


class Homes:
    """A primary database, the loaded library under test and two more client homes."""

    def __init__(self, hass, tmp_path, monkeypatch, role):
        self.hass, self.tmp_path, self.monkeypatch, self.role = hass, tmp_path, monkeypatch, role
        self.after_save = None
        self.counts = {"between": [], "away": []}

    async def set_up(self, hass_client_no_auth):
        hass, tmp_path = self.hass, self.tmp_path
        await hass.config.async_set_time_zone("Europe/Berlin")
        config_dir = tmp_path / "config"
        config_dir.mkdir()
        hass.config.config_dir = str(config_dir)
        hass.config.media_dirs = {"art": str(tmp_path / "FrameArt")}
        loopback = _Loopback()
        self.monkeypatch.setattr(library_runtime, "_build_client", lambda *_: loopback)
        self.monkeypatch.setattr(library_runtime, "CACHE_DIR", tmp_path / "cache")
        assert await async_setup_component(hass, "http", {})
        assert await async_setup_component(hass, DOMAIN, {})
        http = await hass_client_no_auth()
        url = str(http.make_url(""))
        client_secret, client_key = new_key("Another home")

        if self.role == "primary":
            entry, secret, internal = _primary(tmp_path)
            options = {CONF_CLIENT_KEYS: keys_to_options([internal, client_key]), "ai_provider": "none"}
        else:
            entry, secret, options = _client_entry(), client_secret, {}
        self.library_dir = tmp_path / "FrameArt" / "library"
        self.library_dir.mkdir(parents=True)
        loopback.client = ShareClient(http.session, url, secret)
        self.phone = Phone(hass)
        entry.add_to_hass(hass)
        hass.config_entries.async_update_entry(
            entry,
            options={**entry.options, **options, CONF_NOTIFY_ACTIONS: [PHONE], CONF_NOTIFY_PHOTOS: True},
        )
        if self.role == "client":
            self.db = str(tmp_path / "primary.db")
            await hass.async_add_executor_job(prepare_library_database, self.db)
        _fake_clock(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        self.entry = entry
        if self.role == "primary":
            self.db = entry.runtime_data.primary.db_path
        else:
            hass.data[DOMAIN][SHARE_CONTEXT_KEY] = ShareContext(
                db_path=self.db, library_dir=str(self.library_dir),
                thumbs_dir=str(tmp_path / "thumbs"), keys=[client_key],
            )
        self.api = _library_database_client(hass, self.db)
        # The purge action runs on a TV's client, which also has its own database.
        self.tv = SamsungFrameClient(hass, "tv.local")
        self.tv.set_db_path(str(tmp_path / "tv.db"))
        self.tv.set_local_db_path(self.db)

        self.others = {}
        self.share = ShareClient(http.session, url, client_secret)
        for name, counts in self.counts.items():
            self.others[name] = LibrarySync(
                hass, str(tmp_path / f"{name}.db"), self.share, FrameCache(tmp_path / name), lambda: [],
            )
            self.others[name].add_photos_listener(counts.append)

        save = SamsungFrameClient.async_add_local_art

        async def save_then_look(client, *args, **kwargs):
            await save(client, *args, **kwargs)
            if self.after_save:
                await self.after_save()

        self.monkeypatch.setattr(SamsungFrameClient, "async_add_local_art", save_then_look)

    async def sync(self, *others):
        """The library under test syncs, and the named other homes."""
        for sync in (self.entry.runtime_data.sync, *(self.others[name] for name in others)):
            assert (await sync.run()).last_error is None
        await self.hass.async_block_till_done(wait_background_tasks=True)

    async def purge(self):
        await self.tv.async_purge_database()
        assert await self.api.async_get_local_art_paths() == []
        assert await self.api.async_library_rebuild_pending()

    def image(self, name):
        Image.new("RGB", (4, 3), "red").save(self.library_dir / name)

    async def register(self, *names):
        """What Sync library does; in the client role the primary is another box."""
        for name in names:
            if not (self.library_dir / name).exists():
                self.image(name)
        if self.role == "primary":
            await self.hass.services.async_call(DOMAIN, "sync_library", {}, blocking=True)
            return
        for name in names:
            await self.api.async_add_local_art(
                str(self.library_dir / name), "", "", 4, 3, 10, from_library_sync=True,
            )
        await self.api.async_end_library_rebuild()

    async def messages(self):
        sender = self.hass.data[DOMAIN]["alert_sender"]
        sender._now.forward(minutes=40)
        await sender.async_scan()
        return [call["message"].split()[2] for call in self.phone.calls]


@pytest.fixture(params=["primary", "client"])
async def homes(request, hass, tmp_path, monkeypatch, hass_client_no_auth):
    made = Homes(hass, tmp_path, monkeypatch, request.param)
    await made.set_up(hass_client_no_auth)
    yield made
    assert await hass.config_entries.async_unload(made.entry.entry_id)


async def test_purge_and_sync_library_report_no_new_photos(homes, event_updates):  # noqa: F811
    await homes.sync("between", "away")
    await homes.register("a.jpg", "b.jpg")
    await homes.sync("between", "away")
    assert [state.attributes["count"] for state in event_updates] == [2]
    assert await homes.messages() == ["2"]
    assert homes.counts == {"between": [2], "away": [2]}

    await homes.purge()
    await homes.sync("between")
    # During the rebuild an unchanged library is still answered with 304.
    first = await homes.share.fetch_changes(None, None, None)
    assert await homes.share.fetch_changes(first["revision"], first["epoch"], first["etag"]) is None

    homes.after_save = lambda: homes.sync("between")  # every row reaches both homes alone
    await homes.register("a.jpg", "b.jpg")
    homes.after_save = None
    await homes.sync("between", "away")

    assert [state.attributes["count"] for state in event_updates] == [2]
    assert await homes.messages() == ["2"]
    assert homes.counts == {"between": [2], "away": [2]}

    await homes.register("c.jpg")  # after the rebuild a photo is new again
    await homes.sync("between", "away")

    assert [state.attributes["count"] for state in event_updates] == [2, 1]
    assert await homes.messages() == ["2", "1"]
    assert homes.counts == {"between": [2, 1], "away": [2, 1]}


async def test_another_import_during_a_rebuild_is_new(homes):
    await homes.sync("between")
    await homes.purge()
    await homes.sync("between")

    homes.image("inbox.jpg")
    await homes.api.async_add_local_art(str(homes.library_dir / "inbox.jpg"), "", "", 4, 3, 10)
    await homes.sync("between")

    assert homes.counts["between"] == [1]


@pytest.mark.parametrize("homes", ["primary"], indirect=True)
async def test_the_rebuild_ends_when_sync_library_can_register_nothing_more(homes):
    await homes.sync("between")
    await homes.purge()
    (homes.library_dir / "broken.jpg").write_bytes(b"not an image")

    await homes.register("a.jpg")  # one skipped: run it again
    assert await homes.api.async_library_rebuild_pending()
    await homes.register()  # only the broken file is left
    assert not await homes.api.async_library_rebuild_pending()
