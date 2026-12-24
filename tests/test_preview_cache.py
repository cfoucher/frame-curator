"""Cached and resized art preview (frameart-preview-patch).

The dashboard asks Home Assistant for the current art image. These tests pin
the three guarantees of the preview patch:

* a page load opens no TV socket while the media player still reports the
  same content id;
* a preview request answers instead of hanging when the TV is unavailable;
* the browser receives a small JPEG, not the full-size artwork.
"""

import asyncio
import io
from time import monotonic

import pytest
from PIL import Image

from custom_components.frame_curator.api import (
    ART_OPERATION_TIMEOUT_SECONDS,
    DeviceUnavailableError,
    SamsungFrameClient,
)
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.image import _shrink_jpeg
from tests.ha_helpers import MockConfigEntry


@pytest.fixture
def client(hass):
    return SamsungFrameClient(hass, "1.2.3.4")


async def test_cached_preview_skips_the_tv(client, monkeypatch):
    client._art_preview_cache = {"content_id": "MY_F0012", "image": b"x"}
    client._art_preview_cache_time = 0.0
    monkeypatch.setattr(client, "_known_art_content_id", lambda: "MY_F0012")
    called = False

    def fail(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("TV must not be touched")

    monkeypatch.setattr(client, "_make_tv", fail)
    assert await client.async_get_current_art() == {
        "content_id": "MY_F0012",
        "image": b"x",
    }
    assert called is False


async def test_known_content_id_ignores_other_frames(hass, tmp_path):
    """The lookup reads only this entry's media player, never another Frame's."""
    from homeassistant.helpers import entity_registry as er

    entity_registry = er.async_get(hass)

    def _client_for(content_id):
        entry = MockConfigEntry(domain=DOMAIN)
        entry.add_to_hass(hass)
        registry_entry = entity_registry.async_get_or_create(
            "media_player",
            DOMAIN,
            f"frame-{entry.entry_id}",
            config_entry=entry,
        )
        hass.states.async_set(
            registry_entry.entity_id, "idle", {"content_id": content_id}
        )
        client = SamsungFrameClient(hass, "1.2.3.4")
        client.set_db_path(
            str(tmp_path / f"art_library_{entry.entry_id}.db")
        )
        return client

    first = _client_for("MY_F0012")
    second = _client_for("MY_F0013")

    assert first._known_art_content_id() == "MY_F0012"
    assert second._known_art_content_id() == "MY_F0013"


def test_shrink_jpeg_makes_a_smaller_jpeg():
    """A full-size image becomes a 900 px wide JPEG the browser can render."""
    buf = io.BytesIO()
    Image.new("RGB", (2000, 1200), (120, 90, 60)).save(buf, "PNG")
    source = buf.getvalue()

    shrunk = _shrink_jpeg(source)

    assert len(shrunk) < 300_000
    with Image.open(io.BytesIO(shrunk)) as image:
        assert image.format == "JPEG"
        assert image.width == 900


async def test_preview_without_cache_returns_instead_of_hanging(
    client, monkeypatch
):
    """An unavailable TV cannot hang a dashboard request on the timeout."""

    def unavailable(*args, **kwargs):
        raise DeviceUnavailableError("TV offline")

    monkeypatch.setattr(client, "_make_tv", unavailable)
    result = await asyncio.wait_for(
        client.async_get_current_art(), timeout=ART_OPERATION_TIMEOUT_SECONDS
    )
    assert result == {"content_id": None, "image": None}


def test_art_changed_drops_the_preview_cache():
    """A new artwork invalidates the cached preview so the next fetch is fresh."""
    from custom_components.frame_curator import api as api_module

    class RecordingBus:
        def __init__(self):
            self.events = []

        def async_fire(self, event_type, data=None):
            self.events.append((event_type, data))

    class FakeHass:
        def __init__(self):
            self.bus = RecordingBus()

    fake_hass = FakeHass()
    client = SamsungFrameClient(fake_hass, "1.2.3.4")
    client._art_preview_cache = {"content_id": "MY_F0012", "image": b"x"}

    client._fire_art_changed("MY_F0013")

    assert not hasattr(client, "_art_preview_cache")
    assert fake_hass.bus.events == [
        (
            f"{api_module.DOMAIN}_art_changed",
            {"host": "1.2.3.4", "content_id": "MY_F0013"},
        )
    ]


async def test_newer_fetch_replaces_the_cache(client, monkeypatch):
    """A second fetch that saw a new artwork must replace the cached preview."""
    from custom_components.frame_curator import api as api_module

    monkeypatch.setattr(api_module, "ART_PREVIEW_CACHE_SECONDS", 0)
    content_ids = ["MY_F0012", "MY_F0013"]
    fetches = []

    class FakeArt:
        def get_current(self):
            fetches.append(True)
            index = min(len(fetches) - 1, len(content_ids) - 1)
            return {"content_id": content_ids[index]}

        def get_thumbnail(self, content_id):
            return b"preview-" + content_id.encode()

        def close(self):
            return None

    class FakeTV:
        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    monkeypatch.setattr(client, "_make_tv", lambda *_args, **_kwargs: FakeTV())

    first = await client.async_get_current_art()
    second = await client.async_get_current_art()

    assert first == {"content_id": "MY_F0012", "image": b"preview-MY_F0012"}
    assert second == {"content_id": "MY_F0013", "image": b"preview-MY_F0013"}
    assert client._art_preview_cache["content_id"] == "MY_F0013"
    assert client._art_preview_cache["image"] == b"preview-MY_F0013"


# -- 2.0.2: the preview reads the frame cache, not the TV ---------------------

import sqlite3 as _sqlite3
from contextlib import closing as _closing


def _frame_db(path, content_id, name, source_file):
    """A frame DB whose art_library row names a frame-cache upload."""
    with _closing(_sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, source_file TEXT, "
            "on_tv INTEGER, created_at TEXT, name TEXT)"
        )
        conn.execute("CREATE TABLE local_art (file_path TEXT PRIMARY KEY)")
        # Since 2.0 the library file lives elsewhere; the join never matches.
        conn.execute(
            "INSERT INTO local_art (file_path) VALUES (?)", (f"/media/FrameArt/library/{name}",)
        )
        conn.execute(
            "INSERT INTO art_library (content_id, source_file, on_tv, name) VALUES (?, ?, 1, ?)",
            (content_id, source_file, name),
        )


class _ThumbArt:
    def __init__(self, content_id, thumbnail=b"tv-thumb"):
        self.content_id = content_id
        self.thumbnail = thumbnail
        self.thumbnail_calls = []

    def get_current(self):
        return {"content_id": self.content_id}

    def get_thumbnail(self, content_id):
        self.thumbnail_calls.append(content_id)
        return self.thumbnail

    def close(self):
        return None


class _ThumbTV:
    def __init__(self, art):
        self._art = art

    def art(self):
        return self._art

    def close(self):
        return None


async def test_preview_uses_frame_cache_file(hass, tmp_path, monkeypatch):
    """A frame-cache upload previews from the cached file, with no TV thumbnail."""
    cache_dir = tmp_path / "frameart_cache"
    cache_dir.mkdir()
    (cache_dir / "sunset.jpg").write_bytes(b"cached-sunset")
    db = tmp_path / "art_library_x.db"
    _frame_db(db, "MY_F0001", "sunset.jpg", str(cache_dir / "sunset.jpg"))
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(db))
    client.set_cache_dir(cache_dir)
    art = _ThumbArt("MY_F0001")
    monkeypatch.setattr(client, "_make_tv", lambda *a, **k: _ThumbTV(art))

    result = await client.async_get_current_art()

    assert result == {"content_id": "MY_F0001", "image": b"cached-sunset"}
    assert art.thumbnail_calls == []


async def test_preview_falls_back_to_tv_without_cache_file(hass, tmp_path, monkeypatch):
    """No cached file (evicted, or a one-off upload): the TV thumbnail is used."""
    cache_dir = tmp_path / "frameart_cache"
    cache_dir.mkdir()
    db = tmp_path / "art_library_x.db"
    _frame_db(db, "MY_F0001", "sunset.jpg", str(cache_dir / "sunset.jpg"))
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(db))
    client.set_cache_dir(cache_dir)
    art = _ThumbArt("MY_F0001")
    monkeypatch.setattr(client, "_make_tv", lambda *a, **k: _ThumbTV(art))

    result = await client.async_get_current_art()

    assert result == {"content_id": "MY_F0001", "image": b"tv-thumb"}
    assert art.thumbnail_calls == ["MY_F0001"]


async def test_preview_does_not_wait_behind_fill_uploads(hass, tmp_path, monkeypatch):
    """The live hang: fill uploads hold the art lock, the preview must not queue.

    When the media player already reports the content id and the file is in
    the frame cache, the preview answers without the art lock or the TV.
    """
    cache_dir = tmp_path / "frameart_cache"
    cache_dir.mkdir()
    (cache_dir / "sunset.jpg").write_bytes(b"cached-sunset")
    db = tmp_path / "art_library_x.db"
    _frame_db(db, "MY_F0001", "sunset.jpg", str(cache_dir / "sunset.jpg"))
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(db))
    client.set_cache_dir(cache_dir)
    monkeypatch.setattr(client, "_known_art_content_id", lambda: "MY_F0001")

    def fail(*args, **kwargs):
        raise AssertionError("TV must not be touched")

    monkeypatch.setattr(client, "_make_tv", fail)
    await client._art_lock.acquire()  # a fill upload in progress
    try:
        result = await asyncio.wait_for(client.async_get_current_art(), timeout=5)
    finally:
        client._art_lock.release()
    assert result == {"content_id": "MY_F0001", "image": b"cached-sunset"}


async def test_a_late_request_cannot_bring_the_old_picture_back(hass, tmp_path, monkeypatch):
    """A request that began before the picture changed ends after the poll
    dropped the cache, and writes the old picture back. The next request must
    not get it: the media player already reports the new one."""
    cache_dir = tmp_path / "frameart_cache"
    cache_dir.mkdir()
    (cache_dir / "new.jpg").write_bytes(b"new-file")
    db = tmp_path / "art_library_x.db"
    _frame_db(db, "MY_NEW", "new.jpg", str(cache_dir / "new.jpg"))
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(db))
    client.set_cache_dir(cache_dir)
    monkeypatch.setattr(client, "_known_art_content_id", lambda: "MY_NEW")

    def _old_request_ends():
        client._art_preview_cache = {"content_id": "MY_OLD", "image": b"old"}
        client._art_preview_cache_time = monotonic()

    _old_request_ends()
    assert await client.async_get_current_art() == {"content_id": "MY_NEW", "image": b"new-file"}

    # Without a local file the request waits for the lock. The old one ends then.
    (cache_dir / "new.jpg").unlink()
    client._drop_art_preview_cache()
    monkeypatch.setattr(client, "_make_tv", lambda *a, **k: _ThumbTV(_ThumbArt("MY_NEW")))
    await client._art_lock.acquire()
    request = hass.async_create_task(client.async_get_current_art())
    await asyncio.sleep(0.1)
    _old_request_ends()
    client._art_lock.release()
    assert await request == {"content_id": "MY_NEW", "image": b"tv-thumb"}


@pytest.mark.parametrize(
    ("known", "cached"), [("MY_A", "MY_A"), (None, "MY_A"), ("MY_A", None)]
)
async def test_a_fresh_preview_still_answers_at_once(client, monkeypatch, known, cached):
    """Also a failed fetch (no id): it must not flood the TV."""
    client._art_preview_cache = {"content_id": cached, "image": None}
    client._art_preview_cache_time = monotonic()
    monkeypatch.setattr(client, "_known_art_content_id", lambda: known)
    assert await client.async_get_current_art() is client._art_preview_cache


async def test_preview_keeps_legacy_local_art_join(hass, tmp_path, monkeypatch):
    """Pre-2.0 rows uploaded straight from the library still preview locally."""
    library = tmp_path / "library"
    library.mkdir()
    (library / "old.jpg").write_bytes(b"legacy-bytes")
    db = tmp_path / "art_library_x.db"
    with _closing(_sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, source_file TEXT, name TEXT)"
        )
        conn.execute("CREATE TABLE local_art (file_path TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO local_art VALUES (?)", (str(library / "old.jpg"),))
        conn.execute(
            "INSERT INTO art_library VALUES (?, ?, NULL)", ("MY_F0002", str(library / "old.jpg"))
        )
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(db))
    client.set_cache_dir(tmp_path / "empty_cache")
    monkeypatch.setattr(
        "custom_components.frame_curator.api.ensure_allowed_local_path",
        lambda _hass, path: __import__("pathlib").Path(path),
    )
    art = _ThumbArt("MY_F0002")
    monkeypatch.setattr(client, "_make_tv", lambda *a, **k: _ThumbTV(art))

    result = await client.async_get_current_art()

    assert result == {"content_id": "MY_F0002", "image": b"legacy-bytes"}
    assert art.thumbnail_calls == []


def test_preview_deadline_bounds_a_trickling_websocket_frame(monkeypatch):
    """The deadline holds inside one websocket recv, not only between SDK reads.

    websocket-client reads one frame in chunks (``frame_buffer.recv``) and
    loops over ping frames inside a single ``recv()``; each chunk is bounded
    only by the socket's silence timeout. A TV that trickles bytes kept one
    preview read alive for 45 minutes in the field.
    """
    from custom_components.frame_curator import preview_deadline

    now = 0.0
    monkeypatch.setattr(preview_deadline, "monotonic", lambda: now)

    class FrameBuffer:
        def __init__(self, recv_fn):
            self.recv = recv_fn

    class TricklingConnection:
        def __init__(self):
            self.timeouts = []
            self.chunks = 0
            self.frame_buffer = FrameBuffer(self._recv)

        def settimeout(self, seconds):
            self.timeouts.append(seconds)

        def _recv(self, size):
            nonlocal now
            now += 0.25  # never silent long enough to hit the initial socket timeout
            self.chunks += 1
            return b"x"

        def recv(self):
            # One message of 1000 bytes, read chunk by chunk like recv_strict.
            return b"".join(self.frame_buffer.recv(1) for _ in range(1000))

    class Art:
        def __init__(self):
            self.connection = TricklingConnection()

        def _recv_frame(self):
            return "event", {"data": self.connection.recv()}

    art = Art()
    preview_deadline.bound_preview_reads(art, 1.0)
    with pytest.raises(TimeoutError, match="deadline"):
        art._recv_frame()
    assert art.connection.chunks == 4
    assert art.connection.timeouts == [1.0, 1.0, 0.75, 0.5, 0.25]
