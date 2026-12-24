"""Tests for the verified frame cache."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
from pathlib import Path

import pytest
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.frame_curator import share_client
from custom_components.frame_curator.cache import (
    CACHE_DIR,
    THUMB_DIR,
    FrameCache,
)
from custom_components.frame_curator.const import DEFAULT_THUMB_CAP_MB
from custom_components.frame_curator.share_client import (
    ShareClient,
    SourceError,
)

BASE = "https://frameart.example.test"
PREFIX = f"{BASE}/api/frame_curator/share"
PAYLOAD = b"\xff\xd8 jpeg bytes " * 1000
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


def _client(hass) -> ShareClient:
    return ShareClient(async_get_clientsession(hass), BASE, "key")


def _leftovers(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(p.name for p in root.rglob("*") if p.is_file())


def test_default_paths():
    assert CACHE_DIR == Path("/media/frameart_cache")
    assert THUMB_DIR == CACHE_DIR / "thumbs"


def test_default_thumb_cap(tmp_path):
    assert DEFAULT_THUMB_CAP_MB == 400
    assert FrameCache(tmp_path).thumb_cap_bytes == 400 * 1024**2


async def test_fetch_success_verifies_and_places_file(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=PAYLOAD)
    cache = FrameCache(tmp_path)

    await cache.fetch(_client(hass), "a.jpg", len(PAYLOAD), PAYLOAD_SHA.upper())

    assert cache.has("a.jpg")
    assert cache.path("a.jpg").read_bytes() == PAYLOAD
    assert _leftovers(tmp_path) == ["a.jpg"]


async def test_fetch_rejects_wrong_hash_and_cleans_part(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=PAYLOAD)
    cache = FrameCache(tmp_path)

    with pytest.raises(SourceError):
        await cache.fetch(_client(hass), "a.jpg", len(PAYLOAD), "0" * 64)

    assert not cache.has("a.jpg")
    assert _leftovers(tmp_path) == []


async def test_fetch_rejects_wrong_size_and_cleans_part(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=PAYLOAD)
    cache = FrameCache(tmp_path)

    with pytest.raises(SourceError):
        await cache.fetch(_client(hass), "a.jpg", len(PAYLOAD) + 1, None)

    assert _leftovers(tmp_path) == []


async def test_fetch_disk_full_leaves_nothing(
    hass, aioclient_mock, tmp_path, monkeypatch
):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=PAYLOAD)
    real_write = share_client._write_chunk
    calls = 0

    def full_disk(handle, chunk):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise OSError(errno.ENOSPC, "No space left on device")
        real_write(handle, chunk[:10])

    monkeypatch.setattr(share_client, "_write_chunk", full_disk)
    monkeypatch.setattr(share_client, "CHUNK_SIZE", 1024)
    cache = FrameCache(tmp_path)

    with pytest.raises(OSError) as info:
        await cache.fetch(_client(hass), "a.jpg", len(PAYLOAD), PAYLOAD_SHA)

    assert info.value.errno == errno.ENOSPC
    assert calls > 1
    assert _leftovers(tmp_path) == []


async def test_fetch_recreates_missing_cache_dir(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=PAYLOAD)
    root = tmp_path / "gone" / "frameart_cache"
    cache = FrameCache(root)

    await cache.fetch(_client(hass), "a.jpg", len(PAYLOAD), PAYLOAD_SHA)

    assert (root / "a.jpg").read_bytes() == PAYLOAD


async def test_fetch_source_error_cleans_part(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", status=500)
    cache = FrameCache(tmp_path)

    with pytest.raises(SourceError):
        await cache.fetch(_client(hass), "a.jpg", 10, None)

    assert _leftovers(tmp_path) == []


@pytest.mark.parametrize("name", ["", ".", "..", "../x.jpg", "sub/x.jpg", "thumbs", "a.jpg.1.part"])
def test_rejects_unsafe_names(tmp_path, name):
    cache = FrameCache(tmp_path)
    with pytest.raises(ValueError):
        cache.path(name)


def _make(path: Path, size: int, mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def test_evict_removes_unneeded(tmp_path):
    cache = FrameCache(tmp_path)
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _make(tmp_path / name, 10)
    _make(tmp_path / "inflight.jpg.42.part", 10)
    _make(tmp_path / "thumbs" / "a.jpg", 10)

    removed = cache.evict(["a.jpg", "c.jpg"])

    assert removed == ["b.jpg"]
    assert _leftovers(tmp_path) == ["a.jpg", "a.jpg", "c.jpg", "inflight.jpg.42.part"]


def test_evict_keeps_priority_under_cap(tmp_path, caplog):
    cache = FrameCache(tmp_path, cap_bytes=25)
    for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg"):
        _make(tmp_path / name, 10)

    with caplog.at_level(logging.WARNING):
        removed = cache.evict(["a.jpg", "b.jpg", "c.jpg"])

    assert removed == ["d.jpg", "c.jpg"]
    assert cache.has("a.jpg") and cache.has("b.jpg")
    assert not cache.has("c.jpg")
    assert "cap" in caplog.text


def test_evict_missing_root_is_noop(tmp_path):
    assert FrameCache(tmp_path / "missing").evict(["a.jpg"]) == []


async def test_thumb_lru_evicts_oldest(hass, aioclient_mock, tmp_path):
    thumbs = tmp_path / "thumbs"
    _make(thumbs / "old.jpg", 40, mtime=1_000)
    _make(thumbs / "mid.jpg", 40, mtime=2_000)
    _make(thumbs / "new.jpg", 40, mtime=3_000)
    aioclient_mock.get(f"{PREFIX}/thumb/fresh.jpg", content=b"t" * 40)
    cache = FrameCache(tmp_path, thumb_cap_bytes=130)

    path = await cache.thumb(_client(hass), "fresh.jpg")

    assert path == cache.thumb_path("fresh.jpg")
    assert path.read_bytes() == b"t" * 40
    left = sorted(str(p.relative_to(thumbs)) for p in thumbs.rglob("*") if p.is_file())
    assert left == ["420/fresh.jpg.avif", "mid.jpg", "new.jpg"]


async def test_thumb_eviction_skips_files_already_gone(tmp_path, monkeypatch):
    from custom_components.frame_curator import cache as cache_module

    thumbs = tmp_path / "thumbs"
    names = ["gone.jpg", "old.jpg", "420/gone.jpg.avif", "420/old.jpg.avif", "960/gone.jpg.avif", "960/new.jpg.avif"]
    for mtime, name in enumerate(names, 1_000):
        _make(thumbs / name, 40, mtime=mtime)
    listing = cache_module._cache_files

    def then_removed(directory):
        entries = listing(directory)
        for path in directory.glob("gone*"):
            path.unlink()
        return entries

    monkeypatch.setattr(cache_module, "_cache_files", then_removed)
    removed = FrameCache(tmp_path, thumb_cap_bytes=80)._evict_thumbs(thumbs / "960" / "new.jpg.avif")
    assert removed == ["old.jpg"]
    assert _leftovers(thumbs) == ["new.jpg.avif", "old.jpg.avif"]


async def test_thumb_hit_touches_without_download(hass, aioclient_mock, tmp_path):
    thumbs = tmp_path / "thumbs"
    _make(thumbs / "420" / "a.jpg.avif", 5, mtime=1_000)
    cache = FrameCache(tmp_path)

    path = await cache.thumb(_client(hass), "a.jpg")

    assert path == thumbs / "420" / "a.jpg.avif"
    assert path.stat().st_mtime > 1_000
    assert aioclient_mock.call_count == 0


async def test_concurrent_thumb_requests_download_once(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/thumb/a.jpg", content=b"t" * 10)
    cache = FrameCache(tmp_path)
    client = _client(hass)

    paths = await asyncio.gather(*(cache.thumb(client, "a.jpg") for _ in range(3)))

    assert set(paths) == {tmp_path / "thumbs" / "420" / "a.jpg.avif"}
    assert aioclient_mock.call_count == 1
    assert cache._locks == {}


async def test_large_thumb_has_its_own_folder_and_url(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/thumb/a.jpg?width=960", content=b"large")
    cache = FrameCache(tmp_path)

    path = await cache.thumb(_client(hass), "a.jpg", 960)

    assert path == tmp_path / "thumbs" / "960" / "a.jpg.avif"
    assert path.read_bytes() == b"large"


def test_changed_name_drops_its_preview_copies(tmp_path):
    """A name imported again must not keep showing the previous photo."""
    thumbs = tmp_path / "thumbs"
    for edge in ("420", "960"):
        for name in ("a.jpg", "b.jpg"):
            _make(thumbs / edge / f"{name}.avif", 5)

    FrameCache(tmp_path, validate_storage=lambda *_: None).invalidate_changed({"a.jpg": (1, None)})
    assert len(_leftovers(thumbs)) == 4

    # No full image is cached: the previews still go.
    assert FrameCache(tmp_path).invalidate_changed({"a.jpg": (1, None)}) == set()
    assert _leftovers(thumbs) == ["b.jpg.avif", "b.jpg.avif"]


async def test_thumb_miss_failure_cleans_part(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/thumb/a.jpg", status=404)
    cache = FrameCache(tmp_path)

    with pytest.raises(SourceError):
        await cache.thumb(_client(hass), "a.jpg")

    assert _leftovers(tmp_path) == []


async def test_thumb_download_capped(hass, aioclient_mock, tmp_path, monkeypatch):
    """A thumbnail body over the cap (2 MiB) is aborted and leaves nothing."""
    from custom_components.frame_curator import cache as cache_module

    assert cache_module.THUMB_MAX_BYTES == 2 * 1024 * 1024
    monkeypatch.setattr(cache_module, "THUMB_MAX_BYTES", 100)
    aioclient_mock.get(f"{PREFIX}/thumb/big.jpg", content=b"t" * 101)
    aioclient_mock.get(f"{PREFIX}/thumb/ok.jpg", content=b"t" * 100)
    cache = FrameCache(tmp_path)

    with pytest.raises(SourceError):
        await cache.thumb(_client(hass), "big.jpg")
    assert _leftovers(tmp_path) == []
    assert (await cache.thumb(_client(hass), "ok.jpg")).read_bytes() == b"t" * 100


def test_sweep_parts(tmp_path):
    cache = FrameCache(tmp_path)
    _make(tmp_path / "a.jpg", 1)
    _make(tmp_path / "a.jpg.99.part", 1)
    _make(tmp_path / "thumbs" / "b.jpg.98.part", 1)
    _make(tmp_path / "thumbs" / "b.jpg", 1)
    _make(tmp_path / "thumbs" / "420" / "c.jpg.avif.97.part", 1)

    cache.sweep_parts()

    assert _leftovers(tmp_path) == ["a.jpg", "b.jpg"]


def test_sweep_parts_missing_root(tmp_path):
    FrameCache(tmp_path / "missing").sweep_parts()
