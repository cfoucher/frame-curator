"""The card index (websocket) and the local thumbnail and image views."""

from __future__ import annotations

import io
import random
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import quote

import aiohttp
import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.setup import async_setup_component
from PIL import Image

from custom_components.frame_curator import frame_store
from custom_components.frame_curator import index as index_module
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.frame_runtime import FrameRuntime
from custom_components.frame_curator.index import (
    LocalImageView,
    LocalThumbView,
    signed_local_url,
)
from custom_components.frame_curator.media_source import ArtLibraryMediaSource
from custom_components.frame_curator.playlist import Playlist
from custom_components.frame_curator.replica import ensure_replica_schema
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from custom_components.frame_curator.share_client import ShareClient
from custom_components.frame_curator.sync import (
    SIGNAL_SYNC_STATUS,
    SyncStatus,
)
from tests.ha_helpers import MockConfigEntry

BASE = "https://primary.example.test"
PREFIX = f"{BASE}/api/frame_curator/share"
KEY = "client-key-for-tests"
LOCAL = "/api/frame_curator/local"

ROWS = [
    # name, tags, description, processed_at
    ("a.jpg", "Nature, sky", "A meadow", "2026-01-01T00:00:00"),
    ("b c.jpg", "nature", "", "2026-01-02T00:00:00"),
    ("d.png", "city, nature", None, "2026-01-03T00:00:00"),
    ("e#1?.jpg", "", None, "2026-01-04T00:00:00"),
]


@pytest.fixture
def replica_path(tmp_path):
    path = str(tmp_path / "library_replica.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        ensure_replica_schema(conn)
        for name, tags, description, processed_at in ROWS:
            conn.execute(
                "INSERT INTO replica (name, tags, description, processed_at, width, "
                "height, file_size, revision) VALUES (?, ?, ?, ?, 3840, 2160, 4, 1)",
                (name, tags, description, processed_at),
            )
    return path


@pytest.fixture
def frame_db(tmp_path):
    path = str(tmp_path / "art_library_frame.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, is_favorite INTEGER DEFAULT 0, "
            "tags TEXT, category TEXT, source_file TEXT, deleted_at TIMESTAMP, "
            "width INTEGER, height INTEGER, name TEXT, crop_fp TEXT)"
        )
        conn.execute("PRAGMA user_version = 1")
    return path


@pytest.fixture
async def library(hass, aioclient_mock, library_loaded, replica_path):
    library_loaded.replica_path = replica_path
    library_loaded.client = ShareClient(async_get_clientsession(hass), BASE, KEY)
    return library_loaded


@pytest.fixture
async def frame(hass, library, frame_db):
    tv = MagicMock(name="tv")
    tv.async_get_artmode_status = AsyncMock(return_value="on")
    entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "frame.local"}, options={}, title="Living"
    )
    entry.add_to_hass(hass)
    runtime = FrameRuntime(hass, entry, tv, library, frame_db, rng=random.Random(0))
    with closing(sqlite3.connect(frame_db)) as conn, conn:
        frame_store.ensure_frame_schema(conn)
        frame_store.save_playlist(conn, Playlist(["a.jpg", "b c.jpg", "d.png"], 1))
        frame_store.set_rule(conn, "nature")
        frame_store.toggle_favorite(conn, "b c.jpg")
        conn.execute(
            "INSERT INTO art_library (content_id, on_tv, source_file, name) VALUES "
            "('MY_A', 1, '/media/frameart_cache/a.jpg', 'a.jpg'), "
            "('MY_X', 1, 'https://x/y.jpg', 'oneoff/MY_X')"
        )
    await runtime.async_load()
    runtime.request_fill = MagicMock()
    entry.runtime_data = SamsungFrameRuntimeData(client=tv, frame=runtime)
    yield runtime
    await runtime.async_shutdown()


@pytest.fixture
async def ws(hass, hass_ws_client):
    assert await async_setup_component(hass, DOMAIN, {})
    return await hass_ws_client(hass)


async def _index(ws, entry_id, msg_id):
    await ws.send_json(
        {"id": msg_id, "type": f"{DOMAIN}/index", "entry_id": entry_id}
    )
    return await ws.receive_json()


async def test_index_shape_and_flags(hass, ws, frame, library, hass_client_no_auth):
    library.cache.root.mkdir(parents=True, exist_ok=True)
    (library.cache.root / "b c.jpg").write_bytes(b"full")

    reply = await _index(ws, frame.entry.entry_id, 1)

    assert reply["success"], reply
    result = reply["result"]
    assert isinstance(result["generated"], str)
    assert result["frame"] == {
        "entry_id": frame.entry.entry_id,
        "rule": "nature",
        "cursor": 1,
        "playlist": ["a.jpg", "b c.jpg", "d.png"],
        "favorites": ["b c.jpg"],
        "on_tv": ["a.jpg"],
        # 2.1.0: names the art on screen from the media player's content_id.
        "on_tv_ids": {"a.jpg": "MY_A"},
        # 2.0.4: the frame's fit mode; crops are edited on the primary only.
        "fit": "smart",
        "crop_edit": False,
        "tag_edit": False,
        # 3.5.0: the saved rotation the frame is on (none here).
        "saved": None,
    }
    items = {item["id"]: item for item in result["items"]}
    assert set(items) == {"a.jpg", "b c.jpg", "d.png", "e#1?.jpg"}
    assert items["e#1?.jpg"]["tags"] == []
    a = items["a.jpg"]
    assert a["title"] == "a"
    assert a["tags"] == ["nature", "sky"]
    assert a["processed_at"] == "2026-01-01T00:00:00"
    assert a["revision"] == 1
    assert a["cached"] is False
    assert items["b c.jpg"]["cached"] is True
    assert items["d.png"]["tags"] == ["city", "nature"]
    assert a["thumb"].startswith(f"{LOCAL}/thumb/a.jpg?authSig=")
    assert a["full"].startswith(f"{LOCAL}/image/a.jpg?authSig=")
    assert items["b c.jpg"]["thumb"].startswith(f"{LOCAL}/thumb/b%20c.jpg?authSig=")
    assert result["tags"] == [
        {"tag": "nature", "count": 3},
        {"tag": "city", "count": 1},
        {"tag": "sky", "count": 1},
    ]

    # The signed URL is accepted without a session (the cached image).
    client = await hass_client_no_auth()
    response = await client.get(items["b c.jpg"]["full"])
    assert response.status == 200
    assert await response.read() == b"full"
    # Reserved URL characters in a name survive signing.
    (library.cache.root / "e#1?.jpg").write_bytes(b"odd")
    assert items["e#1?.jpg"]["full"].startswith(f"{LOCAL}/image/e%231%3F.jpg?authSig=")
    response = await client.get(items["e#1?.jpg"]["full"])
    assert response.status == 200
    assert await response.read() == b"odd"


async def test_index_names_the_saved_rotation(hass, ws, frame, library):
    from custom_components.frame_curator.saved_rotations import SavedRotations

    saved = SavedRotations(hass)
    await saved.async_load()
    library.saved_rotations = saved
    await saved.async_save("Nature", "nature")
    nature = saved.list()[0]["id"]
    # The library wiring (not under test here) tells the frame of a list change.
    frame.saved_changed()

    # Auto-link is only by set_rule; link the frame to it explicitly.
    await frame.set_saved_link(nature)
    result = (await _index(ws, frame.entry.entry_id, 1))["result"]
    assert result["frame"]["saved"] == {"id": nature, "name": "Nature", "edited": False}

    # A rename shows at once: the notification rebuilds the cached index.
    await saved.async_rename("Nature", "Wild")
    frame.saved_changed()
    result = (await _index(ws, frame.entry.entry_id, 2))["result"]
    assert result["frame"]["saved"]["name"] == "Wild"

    # An edit (rule differs from the saved rule) shows as edited.
    await saved.async_set_rule(nature, "nature, sky")
    frame.saved_changed()
    result = (await _index(ws, frame.entry.entry_id, 3))["result"]
    assert result["frame"]["saved"] == {"id": nature, "name": "Wild", "edited": True}

    # A deleted rotation leaves the frame unsaved.
    await saved.async_delete("Wild")
    frame.saved_changed()
    result = (await _index(ws, frame.entry.entry_id, 4))["result"]
    assert result["frame"]["saved"] is None


async def test_index_is_cached_and_invalidated(hass, ws, frame, library):
    first = (await _index(ws, frame.entry.entry_id, 1))["result"]
    again = (await _index(ws, frame.entry.entry_id, 2))["result"]
    assert again["generated"] == first["generated"]

    # A playlist change (the frame listener) rebuilds it.
    await frame.move_to_end("a.jpg")
    moved = (await _index(ws, frame.entry.entry_id, 3))["result"]
    assert moved["frame"]["playlist"] == ["b c.jpg", "d.png", "a.jpg"]

    # A favourite toggle without a rule still notifies.
    frame._rule = ""
    await frame.toggle_favorite("d.png")
    toggled = (await _index(ws, frame.entry.entry_id, 4))["result"]
    assert toggled["frame"]["favorites"] == ["b c.jpg", "d.png"]

    # A sync result rebuilds it (the cache changed).
    library.cache.root.mkdir(parents=True, exist_ok=True)
    (library.cache.root / "a.jpg").write_bytes(b"full")
    async_dispatcher_send(hass, SIGNAL_SYNC_STATUS, SyncStatus(None, 0, 0, 0, None))
    await hass.async_block_till_done()
    synced = (await _index(ws, frame.entry.entry_id, 5))["result"]
    assert {i["id"]: i["cached"] for i in synced["items"]}["a.jpg"] is True


@pytest.fixture
def sign_spy():
    with patch.object(
        index_module, "async_sign_path", wraps=index_module.async_sign_path
    ) as spy:
        yield spy


async def test_tick_does_not_resign_urls(hass, ws, frame, sign_spy):
    first = (await _index(ws, frame.entry.entry_id, 1))["result"]
    assert sign_spy.call_count == 2 * len(ROWS)

    # A frame event (what a tick, fill or trim sends) and a sync result each
    # rebuild the index, but the token's URLs are reused.
    await frame.move_to_end("a.jpg")
    second = (await _index(ws, frame.entry.entry_id, 2))["result"]
    async_dispatcher_send(hass, SIGNAL_SYNC_STATUS, SyncStatus(None, 0, 0, 0, None))
    await hass.async_block_till_done()
    third = (await _index(ws, frame.entry.entry_id, 3))["result"]

    # The index itself was rebuilt.
    assert second["frame"]["playlist"] == ["b c.jpg", "d.png", "a.jpg"]
    assert sign_spy.call_count == 2 * len(ROWS)
    assert [i["thumb"] for i in third["items"]] == [i["thumb"] for i in first["items"]]


async def test_signature_reuse_wall_clock(hass, ws, frame, sign_spy):
    """Reuse is timed by the wall clock: a suspend (monotonic stalls) still expires."""
    clock = {"wall": 1_000_000.0}
    fake_time = MagicMock()
    fake_time.time = lambda: clock["wall"]
    fake_time.monotonic = lambda: 5.0  # stalls, as across a host suspend
    with patch.object(index_module, "time", fake_time):
        await _index(ws, frame.entry.entry_id, 1)
        signed = sign_spy.call_count
        clock["wall"] += 13 * 3600
        await _index(ws, frame.entry.entry_id, 2)
    assert sign_spy.call_count == signed + 2 * len(ROWS)


async def test_new_name_signed_once(hass, ws, frame, library, sign_spy):
    await _index(ws, frame.entry.entry_id, 1)
    signed = sign_spy.call_count
    with closing(sqlite3.connect(library.replica_path)) as conn, conn:
        conn.execute(
            "INSERT INTO replica (name, tags, processed_at, file_size, revision) "
            "VALUES ('new.jpg', 'fresh', '2026-02-01', 4, 2)"
        )
    async_dispatcher_send(hass, SIGNAL_SYNC_STATUS, SyncStatus(None, 0, 0, 0, None))
    await hass.async_block_till_done()

    result = (await _index(ws, frame.entry.entry_id, 2))["result"]
    assert sign_spy.call_count == signed + 2
    new = next(item for item in result["items"] if item["id"] == "new.jpg")
    assert new["thumb"].startswith(f"{LOCAL}/thumb/new.jpg?authSig=")
    assert new["full"].startswith(f"{LOCAL}/image/new.jpg?authSig=")

    await frame.move_to_end("a.jpg")
    await _index(ws, frame.entry.entry_id, 3)
    assert sign_spy.call_count == signed + 2


async def test_fill_on_one_frame_refreshes_other_frames_cached_flags(
    hass, ws, frame, library, tmp_path
):
    other_db = str(tmp_path / "art_library_other.db")
    with closing(sqlite3.connect(other_db)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "on_tv INTEGER DEFAULT 0, source_file TEXT, name TEXT)"
        )
    other_entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "other.local"}, options={}, title="Study"
    )
    other_entry.add_to_hass(hass)
    other = FrameRuntime(hass, other_entry, MagicMock(), library, other_db)
    await other.async_load()
    other_entry.runtime_data = SamsungFrameRuntimeData(client=MagicMock(), frame=other)

    before = (await _index(ws, other_entry.entry_id, 1))["result"]
    assert {i["id"]: i["cached"] for i in before["items"]}["a.jpg"] is False

    # The first frame's fill puts a.jpg in the shared cache and notifies.
    library.cache.root.mkdir(parents=True, exist_ok=True)
    (library.cache.root / "a.jpg").write_bytes(b"full")
    frame._notify()

    after = (await _index(ws, other_entry.entry_id, 2))["result"]
    assert {i["id"]: i["cached"] for i in after["items"]}["a.jpg"] is True
    await other.async_shutdown()


async def test_index_unknown_frame(hass, ws, frame):
    reply = await _index(ws, "no-such-entry", 1)
    assert reply["success"] is False
    assert reply["error"]["code"] == "not_found"


async def test_frames_lists_loaded_frames(hass, ws, frame):
    entity = er.async_get(hass).async_get_or_create(
        "media_player",
        DOMAIN,
        frame.entry.entry_id,
        config_entry=frame.entry,
        suggested_object_id="living_frame",
    )
    await ws.send_json({"id": 1, "type": f"{DOMAIN}/frames"})
    reply = await ws.receive_json()
    assert reply["success"], reply
    assert reply["result"] == [
        {
            "entry_id": frame.entry.entry_id,
            "title": "Living",
            "media_player": entity.entity_id,
        }
    ]


@pytest.fixture
async def http(hass, library):
    assert await async_setup_component(hass, "http", {})
    hass.http.register_view(LocalThumbView(hass))
    hass.http.register_view(LocalImageView(hass))
    return library


def _avif(size) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(buffer, "AVIF")
    return buffer.getvalue()


def _opened(body: bytes):
    with Image.open(io.BytesIO(body)) as image:
        return image.format, image.size


async def test_local_thumb_fetches_on_miss(
    hass, http, aioclient_mock, hass_client_no_auth
):
    preview = _avif((420, 280))
    aioclient_mock.get(f"{PREFIX}/thumb/b%20c.jpg", content=preview)
    client = await hass_client_no_auth()
    url = signed_local_url(hass, "thumb", "b c.jpg")

    response = await client.get(url, headers={"Accept": "image/avif,image/webp,*/*"})
    assert response.status == 200
    assert response.content_type == "image/avif"
    assert response.headers["Cache-Control"] == "private, max-age=3600"
    assert response.headers["Vary"] == "Accept"
    assert await response.read() == preview
    assert (http.cache.thumb_dir / "420" / "b c.jpg.avif").read_bytes() == preview

    # A browser without AVIF gets a JPEG of the same cached file; the source is not asked again.
    response = await client.get(url)
    assert response.content_type == "image/jpeg"
    assert response.headers["Vary"] == "Accept"
    assert _opened(await response.read()) == ("JPEG", (420, 280))
    assert aioclient_mock.call_count == 1


async def test_local_thumb_width_960(hass, http, aioclient_mock, hass_client_no_auth):
    preview = _avif((960, 640))
    aioclient_mock.get(f"{PREFIX}/thumb/b%20c.jpg?width=960", content=preview)
    client = await hass_client_no_auth()
    # Added after signing: Home Assistant leaves ``width`` out of the signature.
    url = signed_local_url(hass, "thumb", "b c.jpg") + "&width=960"

    response = await client.get(url, headers={"Accept": "image/avif"})
    assert response.status == 200
    assert await response.read() == preview
    assert (http.cache.thumb_dir / "960" / "b c.jpg.avif").read_bytes() == preview

    response = await client.get(url)
    assert _opened(await response.read()) == ("JPEG", (960, 640))


async def test_resolved_media_url_answers_jpeg_without_avif(hass, http, aioclient_mock, hass_client_no_auth):
    """The media source promises JPEG to players that do not ask for AVIF."""
    aioclient_mock.get(f"{PREFIX}/thumb/a.jpg", content=_avif((420, 280)))
    with patch("custom_components.frame_curator.media_source.signed_local_url", side_effect=(
        lambda hass, kind, name, *_args, **_kwargs: signed_local_url(hass, kind, name)
    )):
        media = await ArtLibraryMediaSource(hass).async_resolve_media(MagicMock(identifier="a.jpg"))
    client = await hass_client_no_auth()
    response = await client.get(media.url, headers={"Accept": "*/*"})
    assert media.mime_type == response.content_type == "image/jpeg"


@pytest.mark.parametrize("query", ["", "&width=960"])
async def test_local_thumb_source_errors(hass, http, aioclient_mock, hass_client_no_auth, query):
    source_query = query.replace("&", "?")
    aioclient_mock.get(f"{PREFIX}/thumb/gone.jpg{source_query}", status=404)
    aioclient_mock.get(f"{PREFIX}/thumb/down.jpg{source_query}", exc=aiohttp.ClientConnectionError())
    client = await hass_client_no_auth()

    assert (await client.get(signed_local_url(hass, "thumb", "gone.jpg") + query)).status == 404
    assert (await client.get(signed_local_url(hass, "thumb", "down.jpg") + query)).status == 502


async def test_local_image_streams_uncached_without_caching(
    hass, http, aioclient_mock, hass_client_no_auth
):
    payload = b"x" * 600_000
    aioclient_mock.get(
        f"{PREFIX}/image/d.png", content=payload, headers={"Content-Type": "application/octet-stream"}
    )
    client = await hass_client_no_auth()

    response = await client.get(signed_local_url(hass, "image", "d.png"))

    assert response.status == 200
    assert response.content_type == "image/png"
    assert await response.read() == payload
    root = http.cache.root
    assert not root.exists() or not any(root.iterdir())


async def test_local_image_source_errors(hass, http, aioclient_mock, hass_client_no_auth):
    aioclient_mock.get(f"{PREFIX}/image/gone.jpg", status=404)
    aioclient_mock.get(f"{PREFIX}/image/busy.jpg", status=503)
    aioclient_mock.get(f"{PREFIX}/image/down.jpg", exc=TimeoutError())
    client = await hass_client_no_auth()

    assert (await client.get(signed_local_url(hass, "image", "gone.jpg"))).status == 404
    assert (await client.get(signed_local_url(hass, "image", "busy.jpg"))).status == 502
    assert (await client.get(signed_local_url(hass, "image", "down.jpg"))).status == 502


@pytest.mark.parametrize("kind", ["image", "thumb"])
async def test_local_views_reject_non_library_file_extensions(
    hass, http, aioclient_mock, hass_client_no_auth, kind
):
    name = "note.txt"
    http.cache.root.mkdir(parents=True, exist_ok=True)
    (http.cache.root / name).write_bytes(b"plain text")
    aioclient_mock.get(f"{PREFIX}/{kind}/{name}", content=b"plain text")
    client = await hass_client_no_auth()

    assert (await client.get(signed_local_url(hass, kind, name))).status == 404
    assert aioclient_mock.call_count == 0


async def test_local_views_reject_unsigned_anonymous(
    hass, http, aioclient_mock, hass_client_no_auth
):
    http.cache.root.mkdir(parents=True, exist_ok=True)
    (http.cache.root / "a.jpg").write_bytes(b"full")
    client = await hass_client_no_auth()

    for kind in ("thumb", "image"):
        response = await client.get(f"{LOCAL}/{kind}/a.jpg")
        assert response.status == 401
    # A signature for one name does not open another.
    signed = signed_local_url(hass, "image", "a.jpg")
    forged = signed.replace("/image/a.jpg", "/image/d.png")
    assert (await client.get(forged)).status == 401
    assert aioclient_mock.call_count == 0


async def test_local_views_reject_unsafe_names(hass, http, aioclient_mock, hass_client):
    client = await hass_client()
    for name in ("thumbs", "x.jpg.1.part", ".."):
        for kind in ("thumb", "image"):
            response = await client.get(f"{LOCAL}/{kind}/{quote(name, safe='')}")
            assert response.status in (400, 404), (kind, name, response.status)
    assert aioclient_mock.call_count == 0
