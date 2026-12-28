"""Tests for the library sync and the primary's revision watcher."""

from __future__ import annotations

import asyncio
import copy
import errno
import hashlib
import sqlite3
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock

import aiohttp
import pytest
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util

from custom_components.frame_curator import sync as sync_module
from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.library_db import (
    ensure_revision_schema,
)
from custom_components.frame_curator.playlist import Playlist
from custom_components.frame_curator.replica import (
    all_rows,
    apply_changes,
    ensure_replica_schema,
    replica_state,
)
from custom_components.frame_curator.share_client import (
    ShareClient,
    SourceError,
)
from custom_components.frame_curator.sync import (
    SIGNAL_SYNC_STATUS,
    LibrarySync,
    RevisionWatcher,
    SyncStatus,
)
from custom_components.frame_curator.windows import WindowConfig
from tests.ha_helpers import async_fire_time_changed

BASE = "https://frameart.example.test"
PREFIX = f"{BASE}/api/frame_curator/share"


def _data(name: str) -> bytes:
    return f"jpeg bytes of {name} ".encode() * 50


def _row(name: str, revision: int, tags: str = "red") -> dict:
    data = _data(name)
    return {
        "name": name,
        "tags": tags,
        "description": "",
        "processed_at": f"2026-11-30T00:00:{revision:02d}",
        "width": 10,
        "height": 10,
        "file_size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "revision": revision,
    }


def _change(epoch, revision, rows, deleted=(), full=False, etag=None) -> dict:
    return {
        "epoch": epoch,
        "revision": revision,
        "rows": rows,
        "deleted": list(deleted),
        "full": full,
        "etag": etag if etag is not None else f'"{epoch}-{revision}"',
    }


class FakeClient:
    """Scripted library source; downloads come from ``files``."""

    def __init__(self, responses, files=None):
        self.responses = list(responses)
        self.files = files or {}
        self.calls: list[tuple] = []
        self.downloads: list[str] = []
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()

    async def fetch_changes(self, since, epoch, etag):
        self.calls.append((since, epoch, etag))
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        response = self.responses.pop(0) if self.responses else None
        if isinstance(response, Exception):
            raise response
        return copy.deepcopy(response)

    async def download(self, kind, name, dest, max_bytes=None):
        self.downloads.append(name)
        data = self.files.get(name, _data(name))
        if isinstance(data, Exception):
            raise data
        Path(dest).write_bytes(data)
        return len(data)


class FakeFrame:
    def __init__(self, names, cursor=0, cfg=None):
        self._playlist = Playlist(list(names), cursor if names else -1)
        self._cfg = cfg or WindowConfig()
        self.results = []

    def playlist(self) -> Playlist:
        return self._playlist

    def windows(self) -> WindowConfig:
        return self._cfg

    async def on_library_changed(self, result) -> None:
        self.results.append(result)


def _replica(path) -> tuple[tuple, list[dict]]:
    with closing(sqlite3.connect(path)) as conn:
        return replica_state(conn), all_rows(conn)


def _seed_replica(path, change) -> None:
    with closing(sqlite3.connect(path)) as conn:
        ensure_replica_schema(conn)
        apply_changes(conn, change)
        conn.commit()


def _cached(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.is_file())


def _sync(hass, tmp_path, client, frames):
    cache = FrameCache(tmp_path / "cache")
    replica = str(tmp_path / "library_replica.db")
    return LibrarySync(hass, replica, client, cache, lambda: frames), cache, replica


async def test_first_run_full_then_delta(hass, tmp_path):
    frame = FakeFrame(["a.jpg", "b.jpg"])
    client = FakeClient(
        [
            _change("E", 2, [_row("a.jpg", 1), _row("b.jpg", 2)], full=True),
            _change("E", 3, [_row("a.jpg", 3, tags="blue")], deleted=["b.jpg"]),
            None,
        ]
    )
    sync, cache, replica = _sync(hass, tmp_path, client, [frame])
    seen: list[SyncStatus] = []
    async_dispatcher_connect(hass, SIGNAL_SYNC_STATUS, seen.append)
    assert SIGNAL_SYNC_STATUS == "frame_curator_sync_status"

    status = await sync.run()
    await hass.async_block_till_done()

    assert client.calls == [(None, None, None)]
    state, rows = _replica(replica)
    assert state == ("E", 2)
    assert [r["name"] for r in rows] == ["a.jpg", "b.jpg"]
    assert frame.results[0].added == ["a.jpg", "b.jpg"]
    assert _cached(cache.root) == ["a.jpg", "b.jpg"]
    assert status.items == 2
    assert status.pending == 0
    assert status.cached_bytes == len(_data("a.jpg")) + len(_data("b.jpg"))
    assert status.last_error is None
    assert status.last_run is not None
    assert sync.status is status
    assert seen == [status]

    status = await sync.run()
    await hass.async_block_till_done()

    assert client.calls[1] == (2, "E", '"E-2"')
    state, rows = _replica(replica)
    assert state == ("E", 3)
    assert [(r["name"], r["tags"]) for r in rows] == [("a.jpg", "blue")]
    assert frame.results[1].updated == ["a.jpg"]
    assert frame.results[1].removed == ["b.jpg"]
    assert status.items == 1
    assert client.downloads == ["a.jpg", "b.jpg"]  # A tag change keeps valid bytes.

    # 304: nothing applied, frames not told, the run still completes.
    status = await sync.run()
    await hass.async_block_till_done()
    assert client.calls[2] == (3, "E", '"E-3"')
    assert len(frame.results) == 2
    assert _replica(replica)[0] == ("E", 3)
    assert status.last_error is None
    assert len(seen) == 3


@pytest.mark.parametrize(
    "replacement", [b"new size", b"x" * len(_data("a.jpg"))], ids=["size-changed", "same-size"],
)
async def test_delta_replaces_stale_cached_image(hass, tmp_path, replacement):
    name = "a.jpg"
    changed = {
        **_row(name, 2),
        "file_size": len(replacement),
        "sha256": hashlib.sha256(replacement).hexdigest(),
    }
    client = FakeClient([
        _change("E", 1, [_row(name, 1)], full=True),
        _change("E", 2, [changed]),
    ])
    frame = FakeFrame([name])
    sync, cache, _ = _sync(hass, tmp_path, client, [frame])

    await sync.run()
    assert cache.path(name).read_bytes() == _data(name)
    client.files[name] = replacement
    status = await sync.run()

    assert frame.results[-1].updated == [name]
    assert cache.path(name).read_bytes() == replacement
    assert client.downloads == [name, name]
    assert status.pending == 0
    assert status.last_error is None


async def test_new_replica_row_replaces_preexisting_stale_cache_file(hass, tmp_path):
    name = "a.jpg"
    client = FakeClient([_change("E", 1, [_row(name, 1)], full=True)])
    sync, cache, _ = _sync(hass, tmp_path, client, [FakeFrame([name])])
    cache.root.mkdir()
    cache.path(name).write_bytes(b"x" * len(_data(name)))

    await sync.run()

    assert cache.path(name).read_bytes() == _data(name)
    assert client.downloads == [name]


@pytest.mark.parametrize("unlink_error", [PermissionError, OSError], ids=["read-only", "io-error"])
async def test_replica_advances_when_cache_invalidation_fails(
    hass, tmp_path, monkeypatch, caplog, unlink_error,
):
    changed = _row("a.jpg", 2)
    changed["file_size"] += 1
    client = FakeClient([
        _change("E", 1, [_row("a.jpg", 1)], full=True),
        _change("E", 3, [changed, _row("b.jpg", 3)]),
    ])
    frame = FakeFrame(["a.jpg", "b.jpg"])
    sync, cache, replica = _sync(hass, tmp_path, client, [frame])
    await sync.run()
    unlink = Path.unlink

    def fail_stale_unlink(path, *args, **kwargs):
        if path == cache.path("a.jpg"):
            error = errno.EROFS if unlink_error is PermissionError else errno.EIO
            raise unlink_error(error, "private filesystem details")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_stale_unlink)
    read_only = unlink_error is PermissionError
    if read_only:
        cache.root.chmod(0o555)
    try:
        await sync.run()
    finally:
        if read_only:
            cache.root.chmod(0o755)

    assert _replica(replica)[0] == ("E", 3)
    assert frame.results[-1].updated == ["a.jpg"]
    assert frame.results[-1].added == ["b.jpg"]
    if not read_only:
        assert cache.path("b.jpg").read_bytes() == _data("b.jpg")
    assert "a.jpg" in caplog.text
    assert unlink_error.__name__ in caplog.text
    assert "private filesystem details" not in caplog.text


async def test_stale_cache_error_remains_visible_until_invalidation_succeeds(
    hass, tmp_path, monkeypatch,
):
    name = "a.jpg"
    replacement = b"replacement bytes"
    changed = {
        **_row(name, 2),
        "file_size": len(replacement),
        "sha256": hashlib.sha256(replacement).hexdigest(),
    }
    client = FakeClient([
        _change("E", 1, [_row(name, 1)], full=True),
        _change("E", 2, [changed]),
    ])
    sync, cache, _ = _sync(hass, tmp_path, client, [FakeFrame([name])])
    await sync.run()
    client.files[name] = replacement
    path_to_remove = cache.path(name)
    unlink = Path.unlink
    blocked = True

    def fail_stale_unlink(path, *args, **kwargs):
        if blocked and path == path_to_remove:
            raise PermissionError(errno.EROFS, "read-only")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_stale_unlink)
    first = await sync.run()
    assert first.last_error is not None
    assert "stale" in first.last_error
    assert name in first.last_error
    assert str(cache.root) in first.last_error

    # The source now answers 304. A successful source request does not clear
    # the stale-cache warning while the file is still present.
    second = await sync.run()
    assert second.last_error == first.last_error
    assert path_to_remove.read_bytes() == _data(name)

    blocked = False
    recovered = await sync.run()
    assert recovered.last_error is None
    assert path_to_remove.read_bytes() == replacement


async def test_cache_cap_skips_downloads_that_would_be_evicted(hass, tmp_path):
    names = [f"{i}.jpg" for i in range(4)]
    rows = [_row(name, i + 1) for i, name in enumerate(names)]
    frame = FakeFrame(names)
    client = FakeClient([_change("E", 4, rows, full=True)])
    sync, cache, _ = _sync(hass, tmp_path, client, [frame])
    cache.cap_bytes = len(_data("0.jpg")) * 2
    cache.root.mkdir()
    cache.path("3.jpg").write_bytes(_data("3.jpg"))

    for _ in range(3):
        status = await sync.run()
        assert _cached(cache.root) == ["0.jpg", "1.jpg"]
        assert status.pending == 2
        assert status.cached_bytes == cache.cap_bytes
        assert status.last_error is None

    assert client.downloads == ["0.jpg", "1.jpg"]


async def test_cache_cap_accounts_for_files_without_a_known_size(hass, tmp_path):
    names = ["a.jpg", "b.jpg", "c.jpg"]
    rows = [_row(name, i + 1) for i, name in enumerate(names)]
    rows[0]["file_size"] = None
    client = FakeClient([_change("E", 3, rows, full=True)])
    sync, cache, _ = _sync(hass, tmp_path, client, [FakeFrame(names)])
    cache.cap_bytes = len(_data("a.jpg")) * 2

    await sync.run()
    await sync.run()

    assert client.downloads == ["a.jpg", "b.jpg"]
    assert _cached(cache.root) == ["a.jpg", "b.jpg"]


@pytest.mark.parametrize("retry_after", ["budget_grows", "row_changes"])
async def test_unknown_size_overflow_is_not_retried_until_budget_or_row_changes(
    hass, tmp_path, aioclient_mock, retry_after,
):
    names = ["a.jpg", "b.jpg"]
    image_url = f"{PREFIX}/image/b.jpg"
    unknown = {**_row("b.jpg", 2), "file_size": None}
    aioclient_mock.get(f"{PREFIX}/library", json=_change(
        "E", 2, [_row("a.jpg", 1), unknown], full=True,
    ))
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=_data("a.jpg"))
    aioclient_mock.get(image_url, content=_data("b.jpg"))
    client = ShareClient(async_get_clientsession(hass), BASE, "test-key")
    sync, cache, _ = _sync(hass, tmp_path, client, [FakeFrame(names)])
    cache.cap_bytes = len(_data("a.jpg")) + 10

    first = await sync.run()
    aioclient_mock.get(f"{PREFIX}/library", status=304)
    second = await sync.run()
    third = await sync.run()

    def requests_for_b():
        return sum(str(url) == image_url for _, url, _, _ in aioclient_mock.mock_calls)

    assert requests_for_b() == 1
    assert first.pending == second.pending == third.pending == 1
    assert "cache cap" in first.last_error
    assert second.last_error is third.last_error is None
    assert _cached(cache.root) == ["a.jpg"]

    expected = _data("b.jpg")
    if retry_after == "budget_grows":
        cache.cap_bytes += len(expected)
    else:
        expected = b"new image"
        row = {**unknown, "revision": 3, "sha256": hashlib.sha256(expected).hexdigest()}
        aioclient_mock.get(f"{PREFIX}/library", json=_change("E", 3, [row]))
        aioclient_mock.get(image_url, content=expected)
    result = await sync.run()
    assert requests_for_b() == 2
    assert result.pending == 0
    assert cache.path("b.jpg").read_bytes() == expected


async def test_cache_keeps_a_lower_priority_image_when_replacement_fails(hass, tmp_path):
    names = ["a.jpg", "b.jpg"]
    rows = [_row(name, i + 1) for i, name in enumerate(names)]
    client = FakeClient(
        [_change("E", 2, rows, full=True)],
        files={"a.jpg": SourceError("library source returned HTTP 503", 503)},
    )
    sync, cache, _ = _sync(hass, tmp_path, client, [FakeFrame(names)])
    cache.root.mkdir()
    cache.path("b.jpg").write_bytes(_data("b.jpg"))
    cache.cap_bytes = len(_data("b.jpg"))

    status = await sync.run()

    assert _cached(cache.root) == ["b.jpg"]
    assert status.pending == 1
    assert client.downloads == ["a.jpg"]


async def test_epoch_change_triggers_full_resync(hass, tmp_path):
    frame = FakeFrame(["a.jpg"])
    client = FakeClient(
        [
            _change("E1", 2, [_row("a.jpg", 1), _row("b.jpg", 2)], full=True),
            _change("E2", 1, [_row("c.jpg", 1)], full=True),
        ]
    )
    sync, _cache, replica = _sync(hass, tmp_path, client, [frame])

    await sync.run()
    await sync.run()

    # The stored epoch goes to the source, which answers with a full set.
    assert client.calls[1][:2] == (2, "E1")
    state, rows = _replica(replica)
    assert state == ("E2", 1)
    assert [r["name"] for r in rows] == ["c.jpg"]
    result = frame.results[-1]
    assert result.added == ["c.jpg"]
    assert result.removed == ["a.jpg", "b.jpg"]


async def _assert_failed_run_keeps_state(hass, tmp_path, client):
    replica = str(tmp_path / "library_replica.db")
    _seed_replica(
        replica, _change("E", 2, [_row("a.jpg", 1), _row("b.jpg", 2)], full=True)
    )
    cache = FrameCache(tmp_path / "cache")
    cache.root.mkdir()
    (cache.root / "a.jpg").write_bytes(_data("a.jpg"))
    (cache.root / "stray.jpg").write_bytes(b"not needed")
    frame = FakeFrame(["a.jpg", "b.jpg"])
    sync = LibrarySync(hass, replica, client, cache, lambda: [frame])
    before = _replica(replica)

    status = await sync.run()
    await hass.async_block_till_done()

    assert _replica(replica) == before
    assert _cached(cache.root) == ["a.jpg", "stray.jpg"]
    assert frame.results == []
    assert status.last_error
    assert status.items == 2
    assert status.pending == 1  # b.jpg is needed and not on disk
    return status


async def test_source_401_keeps_replica_and_cache(hass, tmp_path):
    client = FakeClient([SourceError("library source returned HTTP 401", 401)])
    status = await _assert_failed_run_keeps_state(hass, tmp_path, client)
    assert "401" in status.last_error
    assert client.downloads == []


async def test_source_timeout_keeps_state(hass, tmp_path, aioclient_mock):
    aioclient_mock.get(f"{PREFIX}/library", exc=TimeoutError())
    client = ShareClient(async_get_clientsession(hass), BASE, "secret-key")
    status = await _assert_failed_run_keeps_state(hass, tmp_path, client)
    assert "secret-key" not in status.last_error
    assert len(aioclient_mock.mock_calls) == 1


async def test_malformed_change_set_keeps_state(hass, tmp_path):
    client = FakeClient([{"epoch": "E", "revision": "x", "rows": [], "etag": None}])
    await _assert_failed_run_keeps_state(hass, tmp_path, client)


async def test_needed_files_fetched_and_others_evicted(hass, tmp_path):
    names = ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"]
    rows = [_row(name, i + 1) for i, name in enumerate(names)]
    # Window: current + 2 ahead, nothing behind -> b, c, d in that order.
    frame = FakeFrame(names, cursor=1, cfg=WindowConfig(tv=1, ha=1, back=0))
    client = FakeClient(
        [_change("E", 5, rows, full=True)],
        files={"c.jpg": SourceError("library source returned HTTP 404", 404)},
    )
    sync, cache, _replica_path = _sync(hass, tmp_path, client, [frame])
    cache.root.mkdir()
    (cache.root / "a.jpg").write_bytes(_data("a.jpg"))  # in library, not needed
    (cache.root / "old.jpg").write_bytes(b"gone from library")
    (cache.root / "d.jpg").write_bytes(_data("d.jpg"))  # needed, already cached

    status = await sync.run()
    await hass.async_block_till_done()

    assert client.downloads == ["b.jpg", "c.jpg"]  # priority order, d skipped
    assert _cached(cache.root) == ["b.jpg", "d.jpg"]
    assert status.pending == 1
    assert "404" in status.last_error
    assert status.cached_bytes == len(_data("b.jpg")) + len(_data("d.jpg"))


async def test_no_frames_does_not_wipe_cache(hass, tmp_path):
    client = FakeClient([_change("E", 1, [_row("a.jpg", 1)], full=True)])
    sync, cache, _replica_path = _sync(hass, tmp_path, client, [])
    cache.root.mkdir()
    (cache.root / "a.jpg").write_bytes(_data("a.jpg"))

    status = await sync.run()

    assert _cached(cache.root) == ["a.jpg"]
    assert status.pending == 0
    assert status.last_error is None


async def test_concurrent_requests_coalesce(hass, tmp_path):
    client = FakeClient([None, None, None, None])
    client.gate = asyncio.Event()
    sync, _cache, _replica_path = _sync(hass, tmp_path, client, [FakeFrame([])])

    sync.request_run()
    await asyncio.wait_for(client.entered.wait(), 5)
    for _ in range(3):
        sync.request_run()
    client.gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(client.calls) == 2


def _three_file_sync(hass, tmp_path, files):
    names = ["a.jpg", "b.jpg", "c.jpg"]
    rows = [_row(name, i + 1) for i, name in enumerate(names)]
    frame = FakeFrame(names)
    client = FakeClient([_change("E", 3, rows, full=True)], files=files)
    sync, cache, _replica_path = _sync(hass, tmp_path, client, [frame])
    cache.root.mkdir()
    (cache.root / "old.jpg").write_bytes(b"gone from library")
    return sync, cache, client


async def test_transport_error_stops_downloads(hass, tmp_path):
    down = SourceError("library source unreachable (TimeoutError)")
    down.__cause__ = TimeoutError()
    sync, cache, client = _three_file_sync(hass, tmp_path, {"a.jpg": down})

    status = await sync.run()

    assert client.downloads == ["a.jpg"]
    assert "unreachable" in status.last_error
    assert status.pending == 3
    assert _cached(cache.root) == []  # eviction still ran (old.jpg not needed)


async def test_key_refused_and_5xx_stop_downloads(hass, tmp_path):
    for status_code in (401, 503):
        root = tmp_path / str(status_code)
        root.mkdir()
        refused = SourceError(f"HTTP {status_code}", status_code)
        sync, _cache, client = _three_file_sync(hass, root, {"a.jpg": refused})
        await sync.run()
        assert client.downloads == ["a.jpg"]


async def test_404_continues_downloads(hass, tmp_path):
    gone = SourceError("library source returned HTTP 404 for image", 404)
    sync, cache, client = _three_file_sync(hass, tmp_path, {"a.jpg": gone})

    status = await sync.run()

    assert client.downloads == ["a.jpg", "b.jpg", "c.jpg"]
    assert _cached(cache.root) == ["b.jpg", "c.jpg"]
    assert "404" in status.last_error
    assert status.pending == 1


async def test_401_on_library_sets_key_refused(hass, tmp_path):
    client = FakeClient([SourceError("library source returned HTTP 401", 401)])
    sync, _cache, _ = _sync(hass, tmp_path, client, [FakeFrame([])])

    status = await sync.run()

    assert status.error_code == "key_refused"
    assert status.last_error == "library source returned HTTP 401"


@pytest.mark.parametrize("status_code", [403, 404, 503, None])
async def test_403_404_503_and_timeout_are_source(hass, tmp_path, status_code):
    client = FakeClient([SourceError("x", status_code)])
    sync, _cache, _ = _sync(hass, tmp_path, client, [FakeFrame([])])

    status = await sync.run()

    assert status.error_code == "source"


async def test_401_on_a_file_sets_key_refused(hass, tmp_path):
    sync, _cache, _client = _three_file_sync(hass, tmp_path, {"a.jpg": SourceError("x", 401)})

    status = await sync.run()

    assert status.error_code == "key_refused"


async def test_other_file_error_is_file(hass, tmp_path):
    gone = SourceError("x", 404, file_specific=True)
    sync, _cache, _client = _three_file_sync(hass, tmp_path, {"a.jpg": gone})

    status = await sync.run()

    assert status.error_code == "file"


@pytest.mark.parametrize("failure", [SourceError("x", 503), OSError("disk full")])
async def test_a_later_file_error_keeps_key_refused(hass, tmp_path, failure):
    # A 401 ends the downloads, so the refusal comes second here.
    sync, _cache, _client = _three_file_sync(
        hass, tmp_path, {"a.jpg": OSError("disk full"), "b.jpg": SourceError("x", 401)},
    )
    assert (await sync.run()).error_code == "key_refused"

    root = tmp_path / "second"
    root.mkdir()
    sync, _cache, client = _three_file_sync(hass, root, {"a.jpg": failure})
    assert (await sync.run()).error_code == "file"
    assert client.downloads[0] == "a.jpg"


async def test_clean_run_has_no_code(hass, tmp_path):
    sync, _cache, _client = _three_file_sync(hass, tmp_path, {})

    status = await sync.run()

    assert status.last_error is None
    assert status.error_code is None


async def test_an_unexpected_failure_is_internal(hass, tmp_path):
    client = FakeClient([RuntimeError("boom")])
    sync, _cache, _ = _sync(hass, tmp_path, client, [FakeFrame([])])

    status = await sync.run()

    assert status.error_code == "internal"


@pytest.mark.parametrize(
    ("response", "code"),
    [(None, "cache"), (SourceError("x", 401), "key_refused"), (SourceError("x", 503), "source")],
)
async def test_stale_artwork_is_cache_only_without_another_reason(hass, tmp_path, monkeypatch, response, code):
    client = FakeClient([response])
    sync, _cache, _ = _sync(hass, tmp_path, client, [FakeFrame([])])
    # A file that could not be cleared, and still cannot.
    sync._failed_invalidations = {"a.jpg"}
    monkeypatch.setattr(
        "custom_components.frame_curator.sync._retry_invalidations", lambda _path, _cache, retry: retry,
    )

    status = await sync.run()

    assert "Cannot clear stale artwork a.jpg" in status.last_error
    assert status.error_code == code


@pytest.mark.parametrize("first_chunk", [b"", b"partial"])
async def test_image_read_timeout_stops_sync_only_before_body(
    hass, tmp_path, aioclient_mock, monkeypatch, first_chunk,
):
    names = ["a.jpg", "b.jpg"]
    aioclient_mock.get(f"{PREFIX}/library", json=_change(
        "E", 2, [_row(name, i + 1) for i, name in enumerate(names)], full=True,
    ))
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=_data("a.jpg"))
    aioclient_mock.get(f"{PREFIX}/image/b.jpg", content=_data("b.jpg"))
    session = async_get_clientsession(hass)
    client = ShareClient(session, BASE, "test-key")
    sync, cache, _ = _sync(hass, tmp_path, client, [FakeFrame(names)])
    real_iter = aiohttp.StreamReader.iter_chunked
    first = True

    async def read_chunks(reader, chunk_size):
        nonlocal first
        if first:
            first = False
            if first_chunk:
                yield first_chunk
            raise aiohttp.SocketTimeoutError()
        async for chunk in real_iter(reader, chunk_size):
            yield chunk

    monkeypatch.setattr(aiohttp.StreamReader, "iter_chunked", read_chunks)
    status = await sync.run()

    assert list(cache.root.iterdir()) == ([cache.path("b.jpg")] if first_chunk else [])
    assert status.pending == (1 if first_chunk else 2)
    assert status.last_error is not None


async def test_image_deadline_skips_only_the_slow_file(
    hass, tmp_path, aioclient_mock, monkeypatch,
):
    names = ["a.jpg", "b.jpg"]
    aioclient_mock.get(f"{PREFIX}/library", json=_change(
        "E", 2, [_row(name, i + 1) for i, name in enumerate(names)], full=True,
    ))
    for name in names:
        aioclient_mock.get(f"{PREFIX}/image/{name}", content=_data(name))
    client = ShareClient(async_get_clientsession(hass), BASE, "test-key")
    sync, cache, _ = _sync(hass, tmp_path, client, [FakeFrame(names)])
    loop = asyncio.get_running_loop()
    real_time = loop.time
    real_iter = aiohttp.StreamReader.iter_chunked
    elapsed = 0
    first_download = True

    async def read_chunks(reader, chunk_size):
        nonlocal elapsed, first_download
        if first_download:
            first_download = False
            data = _data("a.jpg")
            for index in range(4):
                yield data[index:index + 1]
                elapsed += 21
                # Allow due timers to run after each virtual clock increment.
                await asyncio.sleep(0)
                await asyncio.sleep(0)
            yield data[4:]
            return
        async for chunk in real_iter(reader, chunk_size):
            yield chunk

    monkeypatch.setattr(loop, "time", lambda: real_time() + elapsed)
    monkeypatch.setattr(aiohttp.StreamReader, "iter_chunked", read_chunks)
    status = await sync.run()

    assert _cached(cache.root) == ["b.jpg"]
    assert status.pending == 1
    assert "deadline" in status.last_error


async def test_verification_error_continues_downloads(hass, tmp_path):
    # FrameCache reports a sha256 mismatch as SourceError with no status.
    sync, cache, client = _three_file_sync(
        hass, tmp_path, {"a.jpg": b"x" * len(_data("a.jpg"))}
    )

    status = await sync.run()

    assert client.downloads == ["a.jpg", "b.jpg", "c.jpg"]
    assert _cached(cache.root) == ["b.jpg", "c.jpg"]
    assert "sha256" in status.last_error


async def test_stop_cancels_running_and_queued_runs(hass, tmp_path):
    frame = FakeFrame(["a.jpg"])
    client = FakeClient([_change("E", 1, [_row("a.jpg", 1)], full=True)] * 4)
    client.gate = asyncio.Event()
    sync, cache, _replica_path = _sync(hass, tmp_path, client, [frame])
    seen = []
    async_dispatcher_connect(hass, SIGNAL_SYNC_STATUS, seen.append)

    sync.async_start(timedelta(minutes=15))
    await asyncio.wait_for(client.entered.wait(), 5)
    sync.request_run()  # queued behind the running one
    assert len(sync._tasks) == 2

    await sync.async_stop()

    assert sync._tasks == set()
    client.gate.set()
    sync.request_run()
    await sync.run()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=40))
    await hass.async_block_till_done(wait_background_tasks=True)

    assert len(client.calls) == 1
    assert frame.results == []
    assert seen == []
    assert not cache.root.exists()


async def test_cancelled_queued_run_does_not_block_future_runs(hass, tmp_path):
    client = FakeClient([None, None, None])
    client.gate = asyncio.Event()
    sync, _cache, _replica_path = _sync(hass, tmp_path, client, [FakeFrame([])])

    sync.request_run()
    await asyncio.wait_for(client.entered.wait(), 5)
    running = set(sync._tasks)
    sync.request_run()
    (queued,) = sync._tasks - running
    queued.cancel()
    await asyncio.gather(queued, return_exceptions=True)

    client.gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(client.calls) == 1

    sync.request_run()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(client.calls) == 2


async def test_async_start_runs_now_and_on_interval(hass, tmp_path):
    client = FakeClient([None, None, None])
    sync, _cache, _replica_path = _sync(hass, tmp_path, client, [FakeFrame([])])

    unsub = sync.async_start(timedelta(minutes=15))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(client.calls) == 1

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=16))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(client.calls) == 2

    unsub()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=40))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(client.calls) == 2


@pytest.mark.parametrize("holder", ["writer", "reader"])
async def test_first_sync_waits_for_replica_lock(hass, tmp_path, monkeypatch, holder):
    client = FakeClient([_change("E", 2, [_row("new.jpg", 2)])])
    sync, _cache, replica = _sync(hass, tmp_path, client, [])
    _seed_replica(replica, _change("E", 1, [_row("old.jpg", 1)], full=True))
    loop = asyncio.get_running_loop()
    at_lock = asyncio.Event()
    finished = asyncio.Event()
    connect = sync_module.sqlite_connection

    def trace(statement):
        # Signal just before SQLite attempts the lock the other connection holds.
        if (holder == "writer" and statement.startswith("BEGIN")) or (holder == "reader" and statement == "COMMIT"):
            loop.call_soon_threadsafe(at_lock.set)

    @contextmanager
    def traced_connection(*args, **kwargs):
        with connect(*args, **kwargs) as conn:
            conn.set_trace_callback(trace)
            yield conn

    monkeypatch.setattr(sync_module, "sqlite_connection", traced_connection)
    disconnect = async_dispatcher_connect(hass, SIGNAL_SYNC_STATUS, lambda _status: finished.set())
    try:
        with closing(sqlite3.connect(replica)) as other:
            assert other.execute("PRAGMA journal_mode").fetchone() == ("delete",)
            if holder == "writer":
                other.execute("BEGIN IMMEDIATE")
                other.execute("UPDATE replica SET tags = 'blue' WHERE name = 'old.jpg'")
            else:
                other.execute("BEGIN")
                other.execute("SELECT name FROM replica").fetchall()

            sync.async_start()
            await asyncio.wait_for(at_lock.wait(), 5)
            # The reader holds its lock past SQLite's old five-second timeout.
            hold_for = 0.25 if holder == "writer" else 6
            try:
                await asyncio.wait_for(finished.wait(), hold_for)
            except TimeoutError:
                pass
            finished_while_locked = finished.is_set()
            other.commit()

        await asyncio.wait_for(finished.wait(), 5)
        assert sync.status.last_error is None
        assert not finished_while_locked
        assert sync.status.items == 2
        assert client.calls == [(1, "E", None)]
        state, rows = _replica(replica)
        assert state == ("E", 2)
        assert {r["name"]: r["tags"] for r in rows} == {
            "old.jpg": "blue" if holder == "writer" else "red",
            "new.jpg": "red",
        }
    finally:
        disconnect()
        await sync.async_stop()


async def test_failed_first_sync_keeps_replica_image_count(hass, tmp_path):
    client = FakeClient([RuntimeError("sync stopped before applying changes")])
    sync, _cache, replica = _sync(hass, tmp_path, client, [])
    _seed_replica(replica, _change("E", 1, [_row("old.jpg", 1)], full=True))

    status = await sync.run()

    assert status.error_code == "internal"
    assert status.last_error
    assert status.items == 1


async def test_failed_second_sync_refreshes_replica_image_count(hass, tmp_path):
    client = FakeClient([RuntimeError("fetch failed"), RuntimeError("fetch failed again")])
    sync, _cache, replica = _sync(hass, tmp_path, client, [])
    _seed_replica(replica, _change("E", 1, [], full=True))

    first = await sync.run()
    assert first.last_error
    assert first.items == 0
    _seed_replica(replica, _change("E", 2, [_row("new.jpg", 2)], full=True))

    second = await sync.run()
    assert second.last_error
    assert second.items == 1


_LOCAL_ART_DDL = """
    CREATE TABLE IF NOT EXISTS local_art (
        file_path TEXT PRIMARY KEY, tags TEXT, description TEXT,
        processed_at TIMESTAMP, width INTEGER, height INTEGER,
        file_size INTEGER, is_favorite INTEGER DEFAULT 0
    )
"""


def _library(path: Path) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(_LOCAL_ART_DDL)
        ensure_revision_schema(conn)
        conn.execute(
            "INSERT INTO local_art (file_path, tags) VALUES ('/lib/a.jpg', 'red')"
        )
        conn.commit()


def _outside_write(path: Path, tags: str) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE local_art SET tags = ? WHERE name = 'a.jpg'", (tags,))
        conn.commit()


async def test_watcher_fires_on_outside_write(hass, tmp_path):
    db = tmp_path / "art_library.db"
    _library(db)
    calls = []
    watcher = RevisionWatcher(hass, str(db), lambda: calls.append(1))

    unsub = watcher.async_start()
    await hass.async_block_till_done(wait_background_tasks=True)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == []  # first read is the baseline, no change since

    _outside_write(db, "blue")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=122))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == [1]

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=183))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == [1]

    unsub()
    _outside_write(db, "green")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=244))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == [1]


async def test_watcher_tolerates_missing_db(hass, tmp_path):
    db = tmp_path / "absent" / "art_library.db"
    calls = []
    watcher = RevisionWatcher(hass, str(db), lambda: calls.append(1))

    unsub = watcher.async_start()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == []
    assert not db.exists()  # read-only: never created

    # The DB appearing later is a baseline, not a change.
    db.parent.mkdir()
    _library(db)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=122))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calls == []
    unsub()


@pytest.mark.parametrize(
    "response", [None, SourceError("x", 503), RuntimeError("boom")], ids=["answered", "source-down", "internal"],
)
async def test_status_carries_source_min_client(hass, tmp_path, response):
    client = FakeClient([response, None])
    client.min_client_version = "4.9.0"
    sync, _cache, _ = _sync(hass, tmp_path, client, [FakeFrame([])])

    assert (await sync.run()).source_min_client == "4.9.0"

    client.min_client_version = None
    assert (await sync.run()).source_min_client is None


def _caused(cause: Exception) -> SourceError:
    err = SourceError("library source unreachable")
    err.__cause__ = cause
    return err


@pytest.mark.parametrize(
    ("error", "unreachable"),
    [
        (_caused(aiohttp.ClientConnectionError()), True),
        (_caused(aiohttp.ServerDisconnectedError()), True),
        (_caused(TimeoutError()), True),
        *((SourceError("x", code), True) for code in (502, 504, 521, 522, 523, 524, 525, 526, 530)),
        *((SourceError("x", code), False) for code in (401, 403, 404, 500, 503, 520, 527)),
        (_caused(ValueError("bad json")), False),
        (SourceError("non-object change set"), False),
        (KeyError("epoch"), False),
    ],
)
async def test_only_a_library_request_without_connection_is_unreachable(hass, tmp_path, error, unreachable):
    sync, _cache, _ = _sync(hass, tmp_path, FakeClient([error]), [FakeFrame([])])

    status = await sync.run()

    assert status.unreachable is unreachable
    assert status.error_code == ("key_refused" if isinstance(error, SourceError) and error.status == 401 else "source")


@pytest.mark.parametrize("answer", ["200", "304"])
async def test_a_library_reply_that_was_read_is_reached_also_when_an_image_fails(hass, tmp_path, answer):
    names = ["a.jpg", "b.jpg", "c.jpg"]
    change = _change("E", 3, [_row(name, i + 1) for i, name in enumerate(names)], full=True)
    client = FakeClient(
        [change if answer == "200" else None],
        files={"a.jpg": _caused(aiohttp.ClientConnectionError())},
    )
    sync, _cache, replica = _sync(hass, tmp_path, client, [FakeFrame(names)])
    if answer == "304":
        _seed_replica(replica, change)

    status = await sync.run()

    assert client.downloads == ["a.jpg"]
    assert (status.unreachable, status.error_code) == (False, "file")


async def test_an_image_refused_with_401_after_a_library_reply_is_a_refused_key(hass, tmp_path):
    sync, _cache, _client = _three_file_sync(hass, tmp_path, {"a.jpg": SourceError("x", 401)})

    status = await sync.run()

    assert (status.unreachable, status.error_code) == (False, "key_refused")


async def test_a_local_error_before_the_request_says_nothing_about_the_primary(hass, tmp_path, monkeypatch):
    client = FakeClient([None])
    sync, _cache, _ = _sync(hass, tmp_path, client, [FakeFrame([])])
    monkeypatch.setattr(sync_module, "_read_state", Mock(side_effect=sqlite3.OperationalError("disk I/O error")))

    status = await sync.run()

    assert client.calls == []
    assert (status.unreachable, status.error_code) == (False, "internal")


async def test_tags_listener_gets_the_tags_of_the_added_rows(hass, tmp_path):
    untagged = _row("c.jpg", 4)
    untagged.pop("tags")
    client = FakeClient([
        _change("E", 4, [_row("old.jpg", 2, "edit"), untagged, _row("a.jpg", 3, "city-museum,blue"), _row("b.jpg", 4, "holiday")]),
    ])
    sync, _, replica = _sync(hass, tmp_path, client, [])
    _seed_replica(replica, _change("E", 1, [_row("old.jpg", 1)], full=True))
    batches, counts = [], []
    sync.add_photo_tags_listener(lambda count, tags: batches.append((count, tags)))
    sync.add_photos_listener(counts.append)

    assert (await sync.run()).last_error is None
    assert batches == [(3, ("city-museum,blue", "holiday", None))]
    assert counts == [3]


async def test_tags_listener_is_silent_for_a_baseline_and_for_edits(hass, tmp_path):
    client = FakeClient([
        _change("E", 2, [_row("a.jpg", 1), _row("b.jpg", 2)], full=True),
        _change("E", 3, [_row("a.jpg", 3, "blue")], deleted=["b.jpg"]),
        _change("E2", 4, [_row("c.jpg", 4)], full=True),
        _change("E2", 5, [_row("d.jpg", 5)], full=True),
    ])
    sync, _, replica = _sync(hass, tmp_path, client, [])
    batches = []
    sync.add_photo_tags_listener(lambda count, tags: batches.append((count, tags)))
    for _ in range(3):
        assert (await sync.run()).last_error is None
    Path(replica).unlink()  # rebuild: no baseline remains
    assert (await sync.run()).last_error is None
    assert batches == []


async def test_a_name_that_comes_twice_gives_the_committed_tags_once(hass, tmp_path):
    client = FakeClient([_change("E", 3, [_row("a.jpg", 2, "blue"), _row("a.jpg", 3, "holiday")])])
    sync, _, replica = _sync(hass, tmp_path, client, [])
    _seed_replica(replica, _change("E", 1, [], full=True))
    batches = []
    sync.add_photo_tags_listener(lambda count, tags: batches.append((count, tags)))

    assert (await sync.run()).last_error is None
    assert batches == [(1, ("holiday",))]


async def test_a_failing_tags_listener_does_not_stop_the_sync_or_the_others(hass, tmp_path):
    client = FakeClient([_change("E", 2, [_row("a.jpg", 2, "holiday")]), _change("E", 3, [_row("b.jpg", 3, "blue")])])
    sync, _, replica = _sync(hass, tmp_path, client, [])
    _seed_replica(replica, _change("E", 1, [], full=True))
    batches, counts = [], []

    def fail(_count, _tags):
        raise RuntimeError("listener failed")

    sync.add_photo_tags_listener(fail)
    unsubscribe = sync.add_photo_tags_listener(lambda count, tags: batches.append((count, tags)))
    sync.add_photos_listener(counts.append)
    assert (await sync.run()).last_error is None
    unsubscribe()
    assert (await sync.run()).last_error is None
    assert batches == [(1, ("holiday",))]
    assert counts == [1, 1]
