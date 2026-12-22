"""Thumbnails and content hashes rendered by the library primary."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from custom_components.frame_curator import thumbs
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.library_db import (
    prepare_library_database,
)
from custom_components.frame_curator.roles import LIBRARY_RUNTIME_KEY
from custom_components.frame_curator.thumbs import (
    THUMB_VERSION,
    async_backfill,
    ensure_thumb,
    file_sha256,
    render_thumb,
)


def _jpeg(path, size=(1000, 600), color=(200, 30, 30), exif=None):
    image = Image.new("RGB", size, color)
    kwargs = {"exif": exif} if exif is not None else {}
    image.save(path, "JPEG", **kwargs)
    return path


def _digest(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(autouse=True)
def _library_under_config(request, tmp_path):
    """Library folders in tmp_path count as allowed local paths."""
    if "hass" in request.fixturenames:
        request.getfixturevalue("hass").config.config_dir = str(tmp_path)


def _primary(tmp_path, names=("a.jpg", "b.jpg", "c.jpg")):
    library = tmp_path / "library"
    thumbs_dir = tmp_path / ".thumbs"
    library.mkdir()
    db_path = tmp_path / "art_library.db"
    prepare_library_database(str(db_path))
    with closing(sqlite3.connect(db_path)) as conn:
        for index, name in enumerate(names):
            _jpeg(library / name, color=(index * 40, 10, 10))
            conn.execute(
                "INSERT INTO local_art (file_path, tags) VALUES (?, 't')",
                (str(library / name),),
            )
        conn.commit()
    return SimpleNamespace(
        db_path=str(db_path), library_dir=str(library), thumbs_dir=str(thumbs_dir)
    )


def _hashes(primary) -> dict[str, str | None]:
    with closing(sqlite3.connect(primary.db_path)) as conn:
        return dict(conn.execute("SELECT name, sha256 FROM local_art"))


def test_render_is_420_edge(tmp_path):
    src = _jpeg(tmp_path / "wide.jpg", (1000, 600))
    dest = tmp_path / "out" / "wide.jpg"
    assert render_thumb(src, dest) is True
    with Image.open(dest) as image:
        assert image.format == "JPEG"
        assert image.size == (420, 252)
    assert not list((tmp_path / "out").glob("*.part"))


def test_render_applies_exif_orientation(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees on display
    src = _jpeg(tmp_path / "rot.jpg", (1000, 600), exif=exif)
    dest = tmp_path / "rot_thumb.jpg"
    assert render_thumb(src, dest)
    with Image.open(dest) as image:
        assert image.size == (252, 420)


def test_render_bad_source_returns_false(tmp_path):
    src = tmp_path / "bad.jpg"
    src.write_bytes(b"not an image")
    assert render_thumb(src, tmp_path / "t.jpg") is False
    assert render_thumb(tmp_path / "missing.jpg", tmp_path / "t.jpg") is False
    assert not (tmp_path / "t.jpg").exists()


def test_ensure_thumb_idempotent(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    _jpeg(library / "a.jpg")
    thumbs_dir = tmp_path / ".thumbs"
    first = ensure_thumb(library, thumbs_dir, "a.jpg")
    assert first == thumbs_dir / "a.jpg"
    assert first.is_file()
    with patch.object(thumbs, "render_thumb") as render:
        assert ensure_thumb(library, thumbs_dir, "a.jpg") == first
        render.assert_not_called()


def test_ensure_thumb_missing_or_bad_source_is_none(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    (library / "bad.jpg").write_bytes(b"junk")
    thumbs_dir = tmp_path / ".thumbs"
    assert ensure_thumb(library, thumbs_dir, "missing.jpg") is None
    assert ensure_thumb(library, thumbs_dir, "bad.jpg") is None
    assert ensure_thumb(library, thumbs_dir, "../x.jpg") is None


def test_file_sha256_streams(tmp_path):
    path = tmp_path / "big.bin"
    path.write_bytes(b"x" * (3 * 1024 * 1024 + 5))
    assert file_sha256(path) == _digest(path)


def test_thumb_version_constant():
    assert THUMB_VERSION == 1


async def test_backfill_fills_hash_and_thumb(hass, tmp_path):
    primary = _primary(tmp_path)
    assert set(_hashes(primary).values()) == {None}
    await async_backfill(hass, primary)
    library = tmp_path / "library"
    assert _hashes(primary) == {
        name: _digest(library / name) for name in ("a.jpg", "b.jpg", "c.jpg")
    }
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        assert (tmp_path / ".thumbs" / name).is_file()


async def test_backfill_resumes_after_failure(hass, tmp_path):
    primary = _primary(tmp_path)
    real = thumbs.file_sha256

    def flaky(path):
        if path.name == "b.jpg":
            raise OSError("mount hiccup")
        return real(path)

    with patch.object(thumbs, "file_sha256", side_effect=flaky):
        await async_backfill(hass, primary)
    hashes = _hashes(primary)
    assert hashes["b.jpg"] is None
    assert hashes["a.jpg"] and hashes["c.jpg"]

    # A second pass only touches what is left; finished rows are skipped.
    calls: list[str] = []

    def counting(path):
        calls.append(path.name)
        return real(path)

    with patch.object(thumbs, "file_sha256", side_effect=counting):
        await async_backfill(hass, primary)
    assert calls == ["b.jpg"]
    assert _hashes(primary)["b.jpg"] == _digest(tmp_path / "library" / "b.jpg")

    # A deleted thumbnail is rendered again without rehashing.
    (tmp_path / ".thumbs" / "c.jpg").unlink()
    calls.clear()
    with patch.object(thumbs, "file_sha256", side_effect=counting):
        await async_backfill(hass, primary)
    assert calls == []
    assert (tmp_path / ".thumbs" / "c.jpg").is_file()


async def test_backfill_runs_at_most_two_jobs(hass, tmp_path):
    names = tuple(f"{i}.jpg" for i in range(6))
    primary = _primary(tmp_path, names)
    real = thumbs.file_sha256
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def slow(path):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return real(path)

    with patch.object(thumbs, "file_sha256", side_effect=slow):
        await async_backfill(hass, primary)
    assert state["peak"] == 2
    assert None not in _hashes(primary).values()


async def test_backfill_stops_on_cancel(hass, tmp_path):
    primary = _primary(tmp_path)
    started = threading.Event()
    release = threading.Event()
    calls: list[str] = []

    def blocking(path):
        calls.append(path.name)
        started.set()
        release.wait(5)
        return "0" * 64

    with patch.object(thumbs, "file_sha256", side_effect=blocking):
        task = hass.async_create_task(async_backfill(hass, primary))
        await hass.async_add_executor_job(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
    # Only the jobs already running were started.
    assert len(calls) <= 2


def _backfill_warnings(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == thumbs.__name__ and record.levelno == logging.WARNING
    ]


async def test_backfill_skips_when_library_unreadable(hass, tmp_path, caplog):
    primary = _primary(tmp_path)
    shutil.rmtree(tmp_path / "library")
    with patch.object(thumbs, "index_file") as index:
        await async_backfill(hass, primary)
    index.assert_not_called()
    warnings = _backfill_warnings(caplog)
    assert len(warnings) == 1
    assert "unusable" in warnings[0]
    assert set(_hashes(primary).values()) == {None}


async def test_backfill_stops_after_consecutive_oserrors(hass, tmp_path, caplog):
    names = tuple(f"{i:02}.jpg" for i in range(30))
    primary = _primary(tmp_path, names)
    calls: list[str] = []

    def dead_mount(path):
        calls.append(path.name)
        raise OSError(112, "Host is down")

    with patch.object(thumbs, "file_sha256", side_effect=dead_mount):
        await async_backfill(hass, primary)
    # Ten failures end the pass; at most one more job was already running.
    assert 10 <= len(calls) <= 10 + thumbs.BACKFILL_CONCURRENCY - 1
    stops = [msg for msg in _backfill_warnings(caplog) if "stopping" in msg]
    assert len(stops) == 1


async def test_backfill_skips_missing_files_and_indexes_later_rows(hass, tmp_path, caplog):
    missing = [f"{i:02}.jpg" for i in range(thumbs.MAX_CONSECUTIVE_OS_ERRORS + 2)]
    primary = _primary(tmp_path, [*missing, "later.jpg"])
    for name in missing:
        (tmp_path / "library" / name).unlink()

    await async_backfill(hass, primary)

    assert _hashes(primary)["later.jpg"] == _digest(tmp_path / "library" / "later.jpg")
    assert not any("stopping" in warning for warning in _backfill_warnings(caplog))


async def test_backfill_success_resets_oserror_streak(hass, tmp_path):
    names = tuple(f"{i:02}.jpg" for i in range(24))
    primary = _primary(tmp_path, names)
    real = thumbs.file_sha256
    calls: list[str] = []

    def every_other(path):
        calls.append(path.name)
        if int(path.stem) % 2:
            raise OSError("flaky")
        return real(path)

    with patch.object(thumbs, "file_sha256", side_effect=every_other):
        await async_backfill(hass, primary)
    assert len(calls) == 24


async def test_thumbs_listdir_permission_error_stops_backfill(
    hass, tmp_path, caplog
):
    primary = _primary(tmp_path)
    real_listdir = os.listdir

    def guarded(path="."):
        if os.fspath(path) == primary.thumbs_dir:
            raise PermissionError(13, "Permission denied")
        return real_listdir(path)

    with (
        patch.object(thumbs.os, "listdir", side_effect=guarded),
        patch.object(thumbs, "index_file") as index,
    ):
        await async_backfill(hass, primary)
    index.assert_not_called()
    warnings = _backfill_warnings(caplog)
    assert len(warnings) == 1
    assert "Permission denied" in warnings[0]


async def test_backfill_missing_thumbs_dir_is_first_run(hass, tmp_path):
    primary = _primary(tmp_path)
    assert not os.path.exists(primary.thumbs_dir)
    await async_backfill(hass, primary)
    assert len(os.listdir(primary.thumbs_dir)) == 3


def test_render_uses_draft_for_jpeg(tmp_path):
    from PIL import JpegImagePlugin

    src = _jpeg(tmp_path / "big.jpg", (3000, 2000))
    original = JpegImagePlugin.JpegImageFile.draft
    with patch.object(
        JpegImagePlugin.JpegImageFile, "draft", autospec=True, side_effect=original
    ) as draft:
        assert render_thumb(src, tmp_path / "t.jpg")
    draft.assert_called_once()
    _self, mode, size = draft.call_args.args
    assert (mode, size) == ("RGB", (420, 420))
    with Image.open(tmp_path / "t.jpg") as image:
        assert image.size == (420, 280)


def test_render_concurrency_capped(tmp_path):
    from PIL import ImageOps

    src = _jpeg(tmp_path / "a.jpg", (600, 400))
    real = ImageOps.exif_transpose
    lock = threading.Lock()
    inside = {"now": 0, "peak": 0}
    two_in = threading.Event()
    release = threading.Event()

    def held(image, *args, **kwargs):
        with lock:
            inside["now"] += 1
            inside["peak"] = max(inside["peak"], inside["now"])
            if inside["now"] == 2:
                two_in.set()
        release.wait(5)
        with lock:
            inside["now"] -= 1
        return real(image, *args, **kwargs)

    results: list[bool] = []
    with patch.object(ImageOps, "exif_transpose", side_effect=held):
        threads = [
            threading.Thread(
                target=lambda i=i: results.append(
                    render_thumb(src, tmp_path / f"t{i}.jpg")
                )
            )
            for i in range(3)
        ]
        for thread in threads:
            thread.start()
        try:
            assert two_in.wait(5)
            time.sleep(0.2)
            # The third render waits for a slot instead of decoding.
            assert inside["now"] == 2
        finally:
            release.set()
            for thread in threads:
                thread.join(5)
    assert results == [True, True, True]
    assert inside["peak"] == 2


async def test_curator_import_stores_hash_and_thumb(hass, tmp_path):
    from custom_components.frame_curator.api import SamsungFrameClient
    from custom_components.frame_curator.curator import ContentCurator

    hass.config.config_dir = str(tmp_path)
    inbox = tmp_path / "inbox"
    library = tmp_path / "library"
    inbox.mkdir()
    library.mkdir()
    api = SamsungFrameClient(hass, "frame.local")
    api.set_db_path(str(tmp_path / "tv.db"))
    api.set_local_db_path(str(tmp_path / "local.db"))
    await api.async_initialize_database()
    thumbs_dir = tmp_path / ".thumbs"
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = SimpleNamespace(
        primary=SimpleNamespace(
            db_path=str(tmp_path / "local.db"),
            library_dir=str(library),
            thumbs_dir=str(thumbs_dir),
        )
    )
    entry = SimpleNamespace(
        options={"ai_provider": "none", "inbox_dir": str(inbox), "library_dir": str(library)}
    )
    curator = ContentCurator(hass, entry, api)
    _jpeg(inbox / "new.jpg")
    assert (await curator.async_process_inbox())["count"] == 1
    _jpeg(library / "synced.jpg", color=(1, 2, 3))
    assert (await curator.async_sync_library())["added"] == 1

    with closing(sqlite3.connect(tmp_path / "local.db")) as conn:
        hashes = dict(conn.execute("SELECT name, sha256 FROM local_art"))
    assert hashes == {
        "new.jpg": _digest(library / "new.jpg"),
        "synced.jpg": _digest(library / "synced.jpg"),
    }
    assert (thumbs_dir / "new.jpg").is_file()
    assert (thumbs_dir / "synced.jpg").is_file()
