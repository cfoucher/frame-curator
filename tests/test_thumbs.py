"""Thumbnails and content hashes rendered by the library primary."""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from custom_components.frame_curator import share_api, thumbs
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.library_db import (
    prepare_library_database,
)
from custom_components.frame_curator.roles import LIBRARY_RUNTIME_KEY
from custom_components.frame_curator.share_api import ShareContext, ShareThumbView
from custom_components.frame_curator.thumbs import (
    THUMB_VERSION,
    async_backfill,
    ensure_thumb,
    file_sha256,
    index_file,
    preview_as_jpeg,
    preview_path,
    render_previews,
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


def _size(path):
    with Image.open(path) as image:
        assert image.format == "AVIF"
        return image.size


def _files(root) -> list[str]:
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


def test_render_makes_both_avif_sizes(tmp_path):
    src = _jpeg(tmp_path / "wide.jpg", (1000, 600))
    out = tmp_path / "out"
    assert render_previews(src, out, "wide.jpg") is True
    assert _size(out / "420" / "wide.jpg.avif") == (420, 252)
    assert _size(out / "960" / "wide.jpg.avif") == (960, 576)
    assert _files(out) == ["420/wide.jpg.avif", "960/wide.jpg.avif"]


def test_render_applies_exif_orientation(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90 degrees on display
    src = _jpeg(tmp_path / "rot.jpg", (1000, 600), exif=exif)
    assert render_previews(src, tmp_path / "out", "rot.jpg")
    assert _size(preview_path(tmp_path / "out", "rot.jpg", 420)) == (252, 420)
    assert _size(preview_path(tmp_path / "out", "rot.jpg", 960)) == (576, 960)


def test_render_bad_source_returns_false(tmp_path):
    src = tmp_path / "bad.jpg"
    src.write_bytes(b"not an image")
    out = tmp_path / "out"
    assert render_previews(src, out, "bad.jpg") is False
    assert render_previews(tmp_path / "missing.jpg", out, "missing.jpg") is False
    assert _files(out) == []


def test_previews_carry_no_color_profile(tmp_path):
    """Pillow copies the source's profile into AVIF; a large one would dwarf the preview."""
    src = tmp_path / "a.jpg"
    Image.new("RGB", (1000, 600), (200, 30, 30)).save(src, "JPEG", icc_profile=b"p" * 500_000)
    assert render_previews(src, tmp_path / "out", "a.jpg")
    for edge in (420, 960):
        path = preview_path(tmp_path / "out", "a.jpg", edge)
        assert path.stat().st_size < 100_000
        with Image.open(path) as image:
            assert not image.info.get("icc_profile")

    buffer = io.BytesIO()
    Image.new("RGB", (960, 576), (200, 30, 30)).save(buffer, "AVIF", icc_profile=b"p" * 5000)
    with Image.open(io.BytesIO(preview_as_jpeg(buffer.getvalue()))) as image:
        assert (image.format, image.size) == ("JPEG", (960, 576))
        assert not image.info.get("icc_profile")


def test_ensure_thumb_idempotent(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    _jpeg(library / "a.jpg")
    thumbs_dir = tmp_path / ".thumbs"
    assert ensure_thumb(library, thumbs_dir, "a.jpg") is True
    with patch.object(thumbs, "render_previews") as render:
        assert ensure_thumb(library, thumbs_dir, "a.jpg") is True
        render.assert_not_called()
    # Either size missing makes both again.
    preview_path(thumbs_dir, "a.jpg", 960).unlink()
    assert ensure_thumb(library, thumbs_dir, "a.jpg") is True
    assert preview_path(thumbs_dir, "a.jpg", 960).is_file()


def test_ensure_thumb_missing_or_bad_source_is_false(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    (library / "bad.jpg").write_bytes(b"junk")
    thumbs_dir = tmp_path / ".thumbs"
    assert ensure_thumb(library, thumbs_dir, "missing.jpg") is False
    assert ensure_thumb(library, thumbs_dir, "bad.jpg") is False
    assert ensure_thumb(library, thumbs_dir, "../x.jpg") is False


def _import(primary, name="a.jpg", inbox_dir=None):
    """Index ``name`` as a finished import does."""
    return index_file(
        primary.db_path, primary.library_dir, primary.thumbs_dir, name, None,
        os.path.join(primary.library_dir, name), inbox_dir,
    )


def test_import_replaces_previews_of_a_reused_name(tmp_path):
    primary = _primary(tmp_path, ("a.jpg",))
    _import(primary)
    assert _size(preview_path(primary.thumbs_dir, "a.jpg", 420)) == (420, 252)

    _jpeg(tmp_path / "library" / "a.jpg", (300, 300))
    order = []
    render, store = thumbs.render_previews, thumbs.store_sha256
    with (
        patch.object(thumbs, "render_previews", side_effect=lambda *a: order.append("render") or render(*a)),
        patch.object(thumbs, "store_sha256", side_effect=lambda *a: order.append("store") or store(*a)),
    ):
        _import(primary)
    assert _size(preview_path(primary.thumbs_dir, "a.jpg", 420)) == (300, 300)
    # The hash raises the row's revision: clients refetch only after the new previews exist.
    assert order == ["render", "store"]


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("running", ["view", "backfill"])
async def test_import_waits_for_a_running_render_of_the_same_name(hass, tmp_path, running, cancelled):
    """A render that began with the previous photo must not finish last."""
    primary = _primary(tmp_path, ("a.jpg",))
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = SimpleNamespace(primary=primary)
    reading, finish, ended = threading.Event(), threading.Event(), threading.Event()
    real, render = thumbs.open_image, thumbs.render_previews

    @contextmanager
    def first_one_is_slow(*args, **kwargs):
        with real(*args, **kwargs) as image:
            if not reading.is_set():
                image.load()
                reading.set()
                finish.wait(10)
            yield image

    def note_the_end_of_the_first(*args):
        first = not reading.is_set()
        try:
            return render(*args)
        finally:
            if first:
                ended.set()

    with (
        patch.object(thumbs, "open_image", first_one_is_slow),
        patch.object(thumbs, "render_previews", note_the_end_of_the_first),
    ):
        if running == "view":
            context = ShareContext(primary.db_path, primary.library_dir, primary.thumbs_dir, keys=[])
            older = asyncio.create_task(ShareThumbView(hass)._render(context, "a.jpg"))
        else:
            older = asyncio.create_task(async_backfill(hass, primary))
        assert await hass.async_add_executor_job(reading.wait, 10)
        if cancelled:
            older.cancel()
        photo = tmp_path / "library" / "a.jpg"
        photo.unlink()
        _jpeg(photo, (300, 300))
        importing = asyncio.create_task(thumbs.async_index_new_file(hass, str(photo)))
        await asyncio.sleep(0.3)
        finish.set()
        await asyncio.gather(older, importing, return_exceptions=cancelled)
        # A cancelled caller may be gone before its worker.
        assert await hass.async_add_executor_job(ended.wait, 10)
    for edge in (420, 960):
        assert _size(preview_path(primary.thumbs_dir, "a.jpg", edge)) == (300, 300)


async def test_import_does_not_wait_for_a_view_without_a_render_slot(hass, tmp_path):
    primary = _primary(tmp_path, ("a.jpg",))
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = SimpleNamespace(primary=primary)
    slots = share_api._loop_render_slots()
    for _ in range(thumbs.RENDER_CONCURRENCY):
        await slots.acquire()
    context = ShareContext(primary.db_path, primary.library_dir, primary.thumbs_dir, keys=[])
    view = asyncio.create_task(ShareThumbView(hass)._render(context, "a.jpg"))
    await asyncio.sleep(0.05)
    async with asyncio.timeout(5):
        await thumbs.async_index_new_file(hass, os.path.join(primary.library_dir, "a.jpg"))
    assert _hashes(primary)["a.jpg"] is not None
    for _ in range(thumbs.RENDER_CONCURRENCY):
        slots.release()
    assert await view is None
    assert not slots.locked()


def test_import_makes_no_preview_when_the_old_one_stays(tmp_path):
    primary = _primary(tmp_path, ("a.jpg",))
    _import(primary)
    source = _jpeg(tmp_path / "library" / "a.jpg", (300, 300))
    with (
        patch.object(thumbs.Path, "unlink", side_effect=PermissionError),
        patch.object(thumbs, "render_previews") as render,
    ):
        _import(primary)
    render.assert_not_called()
    assert _hashes(primary) == {"a.jpg": _digest(source)}


def test_failed_import_render_leaves_no_old_preview(tmp_path):
    primary = _primary(tmp_path, ("a.jpg",))
    _import(primary)
    source = _jpeg(tmp_path / "library" / "a.jpg", (300, 300))
    with patch.object(thumbs, "render_previews", return_value=False):
        _import(primary)
    assert _files(tmp_path / ".thumbs") == []
    assert _hashes(primary) == {"a.jpg": _digest(source)}
    # The first view makes them from the new photo.
    assert ensure_thumb(tmp_path / "library", tmp_path / ".thumbs", "a.jpg")
    assert _size(preview_path(primary.thumbs_dir, "a.jpg", 420)) == (300, 300)


@pytest.mark.parametrize("case", ["420-is-library", "960-is-library", "library-is-420", "420-is-inbox"])
def test_linked_size_folder_never_touches_an_original(tmp_path, case):
    """``a.jpg``'s preview would have the path of another original, ``a.jpg.avif``."""
    previews = tmp_path / ".thumbs"
    library, inbox = tmp_path / "library", tmp_path / "inbox"
    if case == "library-is-420":
        library = previews / "420"
    library.mkdir(parents=True)
    inbox.mkdir()
    previews.mkdir(exist_ok=True)
    originals = inbox if case == "420-is-inbox" else library
    if case != "library-is-420":
        (previews / case[:3]).symlink_to(originals, target_is_directory=True)
    source = _jpeg(library / "a.jpg")
    other = originals / "a.jpg.avif"
    Image.new("RGB", (50, 40), (1, 2, 3)).save(other, "AVIF")
    before = {path: path.read_bytes() for path in (source, other)}
    db_path = tmp_path / "art_library.db"
    prepare_library_database(str(db_path))

    index_file(str(db_path), str(library), str(previews), "a.jpg", None, str(source), str(inbox))
    assert ensure_thumb(library, previews, "a.jpg", inbox) is False

    assert {path: path.read_bytes() for path in (source, other)} == before
    assert {path.name for path in tmp_path.rglob("*.avif")} == {"a.jpg.avif"}
    assert not list(tmp_path.rglob("*.part"))


def test_file_sha256_streams(tmp_path):
    path = tmp_path / "big.bin"
    path.write_bytes(b"x" * (3 * 1024 * 1024 + 5))
    assert file_sha256(path) == _digest(path)


def test_thumb_version_constant():
    assert THUMB_VERSION == 1


def _has_previews(thumbs_dir, name) -> bool:
    return all(preview_path(thumbs_dir, name, edge).is_file() for edge in (420, 960))


async def test_backfill_fills_hash_and_thumb(hass, tmp_path):
    primary = _primary(tmp_path)
    assert set(_hashes(primary).values()) == {None}
    await async_backfill(hass, primary)
    library = tmp_path / "library"
    assert _hashes(primary) == {
        name: _digest(library / name) for name in ("a.jpg", "b.jpg", "c.jpg")
    }
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        assert _has_previews(primary.thumbs_dir, name)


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

    # A missing preview is left to the first view: this pass only fills hashes.
    preview_path(primary.thumbs_dir, "c.jpg", 420).unlink()
    calls.clear()
    with patch.object(thumbs, "file_sha256", side_effect=counting):
        await async_backfill(hass, primary)
    assert calls == []
    assert not preview_path(primary.thumbs_dir, "c.jpg", 420).exists()


async def test_backfill_leaves_hashed_rows_alone(hass, tmp_path):
    primary = _primary(tmp_path)
    await async_backfill(hass, primary)
    shutil.rmtree(primary.thumbs_dir)
    with patch.object(thumbs, "index_file") as index:
        await async_backfill(hass, primary)
    index.assert_not_called()
    assert not os.path.exists(primary.thumbs_dir)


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


async def test_backfill_missing_thumbs_dir_is_first_run(hass, tmp_path):
    primary = _primary(tmp_path)
    assert not os.path.exists(primary.thumbs_dir)
    await async_backfill(hass, primary)
    assert all(_has_previews(primary.thumbs_dir, name) for name in ("a.jpg", "b.jpg", "c.jpg"))


def test_render_uses_draft_for_jpeg(tmp_path):
    from PIL import JpegImagePlugin

    src = _jpeg(tmp_path / "big.jpg", (3000, 2000))
    original = JpegImagePlugin.JpegImageFile.draft
    with patch.object(
        JpegImagePlugin.JpegImageFile, "draft", autospec=True, side_effect=original
    ) as draft:
        assert render_previews(src, tmp_path, "t.jpg")
    # One decode serves both sizes.
    draft.assert_called_once()
    _self, mode, size = draft.call_args.args
    assert (mode, size) == ("RGB", (960, 960))
    assert _size(preview_path(tmp_path, "t.jpg", 420)) == (420, 280)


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
                    render_previews(src, tmp_path / f"t{i}", "a.jpg")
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


async def _curator(hass, tmp_path, thumbs_dir):
    """A curator whose primary keeps its previews in ``thumbs_dir``."""
    from custom_components.frame_curator.api import SamsungFrameClient
    from custom_components.frame_curator.curator import ContentCurator

    inbox = tmp_path / "inbox"
    library = tmp_path / "library"
    inbox.mkdir()
    library.mkdir()
    api = SamsungFrameClient(hass, "frame.local")
    api.set_db_path(str(tmp_path / "tv.db"))
    api.set_local_db_path(str(tmp_path / "local.db"))
    await api.async_initialize_database()
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = SimpleNamespace(
        primary=SimpleNamespace(
            db_path=str(tmp_path / "local.db"),
            library_dir=str(library),
            inbox_dir=str(inbox),
            thumbs_dir=str(thumbs_dir),
        )
    )
    entry = SimpleNamespace(
        options={"ai_provider": "none", "inbox_dir": str(inbox), "library_dir": str(library)}
    )
    return ContentCurator(hass, entry, api), inbox, library


def _local_hashes(tmp_path):
    with closing(sqlite3.connect(tmp_path / "local.db")) as conn:
        return dict(conn.execute("SELECT name, sha256 FROM local_art"))


async def test_curator_import_stores_hash_and_thumb(hass, tmp_path):
    thumbs_dir = tmp_path / ".thumbs"
    curator, inbox, library = await _curator(hass, tmp_path, thumbs_dir)
    _jpeg(inbox / "new.jpg")
    assert (await curator.async_process_inbox())["count"] == 1
    _jpeg(library / "synced.jpg", color=(1, 2, 3))
    assert (await curator.async_sync_library())["added"] == 1

    assert _local_hashes(tmp_path) == {
        "new.jpg": _digest(library / "new.jpg"),
        "synced.jpg": _digest(library / "synced.jpg"),
    }
    assert _has_previews(thumbs_dir, "new.jpg")
    assert _has_previews(thumbs_dir, "synced.jpg")


async def test_import_passes_the_inbox_to_the_folder_check(hass, tmp_path):
    thumbs_dir = tmp_path / ".thumbs"
    curator, inbox, library = await _curator(hass, tmp_path, thumbs_dir)
    thumbs_dir.mkdir()
    (thumbs_dir / "420").symlink_to(inbox, target_is_directory=True)
    _jpeg(library / "synced.jpg")
    assert (await curator.async_sync_library())["added"] == 1
    assert _files(inbox) == []
    assert _local_hashes(tmp_path) == {"synced.jpg": _digest(library / "synced.jpg")}


async def test_previews_inside_the_library_folder_harm_nothing(hass, tmp_path):
    curator, inbox, library = await _curator(hass, tmp_path, tmp_path / "library")
    _jpeg(inbox / "new.jpg")
    assert (await curator.async_process_inbox())["count"] == 1
    assert _has_previews(library, "new.jpg")
    before = _digest(library / "new.jpg")
    assert (await curator.async_sync_library())["added"] == 0
    assert _local_hashes(tmp_path) == {"new.jpg": before}
    assert _digest(library / "new.jpg") == before
