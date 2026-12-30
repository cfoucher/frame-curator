"""Exercise normal Frame setup across the Replica, cache and saved rotations."""

import hashlib
import io
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from custom_components.frame_curator import library_runtime
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.const import CONF_INBOX_COORDINATION_DIR, CONF_KIND, CONF_LIBRARY_DIR, DOMAIN, KIND_FRAME
from custom_components.frame_curator.database import entry_database_path
from custom_components.frame_curator.media_source import ArtLibraryMediaSource
from custom_components.frame_curator.saved_rotations import STORAGE_KEY
from tests.ha_helpers import MockConfigEntry
from tests.test_inbox_coordination import READY, external_lock, provision_gate
from tests.test_library_runtime import _primary
from tests.test_library_runtime import cache_root as cache_root
from tests.test_library_runtime import http as http
from tests.test_upload_faults import _fake_samsungtvws, _UploadArt

pytestmark = pytest.mark.no_library


async def test_normal_frame_sync_browse_and_saved_rotation(
    http, hass, tmp_path, cache_root, monkeypatch, aioclient_mock, hass_client,
):
    monkeypatch.setattr(library_runtime, "async_at_started", lambda *_: lambda: None)
    monkeypatch.setattr(
        SamsungFrameClient, "async_connect_and_pair",
        AsyncMock(side_effect=ConnectionError("Synthetic sleeping Frame")),
    )
    monkeypatch.setattr("custom_components.frame_curator.TV_PROBE_SECONDS", 0)
    entry, _, _ = _primary(tmp_path)
    entry.add_to_hass(hass)
    store = Path(hass.config.path(".storage", STORAGE_KEY))
    store.parent.mkdir(exist_ok=True)
    store.write_text(json.dumps({
        "version": 2, "minor_version": 1, "key": STORAGE_KEY,
        "data": {"rotations": [{"id": "stable", "name": "Kept", "rule": "blue"}]},
    }))
    library = Path(entry.options[CONF_LIBRARY_DIR])
    library.mkdir(parents=True)
    image = library / "art.png"
    Image.new("RGB", (10, 10), "blue").save(image)
    original = image.read_bytes()
    thumb = io.BytesIO()
    Image.new("RGB", (4, 4), "blue").save(thumb, "AVIF")
    source = library_runtime.loopback_url(hass) + "/api/frame_curator/share"
    aioclient_mock.get(f"{source}/library", json={
        "epoch": "synthetic", "revision": 3, "full": True,
        "rows": [{
            "name": "art.png", "tags": "blue", "revision": 3,
            "file_size": len(original), "sha256": hashlib.sha256(original).hexdigest(),
        }],
        "deleted": [],
    })
    aioclient_mock.get(f"{source}/image/art.png", content=original)
    aioclient_mock.get(f"{source}/thumb/art.png", content=thumb.getvalue(), headers={"Content-Type": "image/avif"})

    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    frame_entry = MockConfigEntry(
        domain=DOMAIN, version=4, title="Synthetic Frame",
        data={CONF_KIND: KIND_FRAME, "host": "192.0.2.15"},
    )
    frame_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(frame_entry.entry_id), frame_entry.reason
    runtime = entry.runtime_data
    runtime.sync.async_start()
    assert (await runtime.sync.run()).items == 1
    assert runtime.frames[frame_entry.entry_id] is frame_entry.runtime_data.frame
    assert runtime.saved_rotations.get("stable") == {"id": "stable", "name": "Kept", "rule": "blue"}

    reply = await hass.services.async_call(
        DOMAIN, "set_rule", {"rule": "blue", "saved_link": "stable"},
        blocking=True, return_response=True,
    )
    assert reply == {"error": None, "count": 1}
    await runtime.sync.run()
    assert (cache_root / "art.png").read_bytes() == original
    await runtime.saved_rotations.async_rename("Kept", "Renamed")
    assert json.loads(store.read_text())["data"]["rotations"][0]["name"] == "Renamed"
    assert frame_entry.runtime_data.frame.saved_link()["id"] == "stable"

    media = await ArtLibraryMediaSource(hass).async_browse_media(SimpleNamespace(identifier=None))
    assert [child.identifier for child in media.children] == ["art.png"]
    client = await hass_client()
    async with client.get(media.children[0].thumbnail, headers={"Accept": "image/avif"}) as response:
        assert response.status == 200
        assert await response.read() == thumb.getvalue()
    assert runtime.cache.thumb_path("art.png", 420).read_bytes() == thumb.getvalue()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux flock coordination")
async def test_frame_upload_initializes_and_tracks_with_busy_primary_gate(http, hass, tmp_path, cache_root, monkeypatch):
    monkeypatch.setattr(library_runtime, "async_at_started", lambda *_: lambda: None)
    gate = provision_gate(tmp_path)
    generation = b"left by strict mode"
    (gate / "gate.generation").write_bytes(generation)
    entry, _, _ = _primary(tmp_path)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_INBOX_COORDINATION_DIR: str(gate)})
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    db = Path(entry.runtime_data.primary.db_path)
    db_before = db.read_bytes()
    frame_db = Path(entry_database_path(hass, "offline-frame"))
    assert not frame_db.exists()
    client = SamsungFrameClient(hass, "192.0.2.1")
    client.set_db_path(str(frame_db))
    client.set_local_db_path(str(db))
    art = _UploadArt()
    monkeypatch.setitem(sys.modules, "samsungtvws", _fake_samsungtvws(art))
    image = io.BytesIO()
    Image.new("RGB", (64, 36), "navy").save(image, "JPEG")

    async with external_lock(gate) as (_, status):
        assert status == b"locked"
        result = await client.async_upload_image(image.getvalue(), tags="frame tag", crop_fp="crop")

    assert result == "MY_OK"
    assert art.upload_calls == art.select_calls == 1
    with closing(sqlite3.connect(f"{frame_db.as_uri()}?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT content_id, on_tv, tags, crop_fp FROM art_library").fetchall() == [("MY_OK", 1, "frame tag", "crop")]
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'local_art'").fetchall() == []
    assert db.read_bytes() == db_before
    assert (gate / "gate.generation").read_bytes() == generation
    assert (gate / "gate.state").read_bytes() == READY
