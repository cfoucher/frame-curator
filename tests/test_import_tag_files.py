"""Test both import paths with real images and the real library database."""

import asyncio
import errno
import hashlib
import os
import sqlite3
import sys
import threading
from contextlib import contextmanager
from datetime import datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from custom_components.frame_curator import curator as curator_module
from custom_components.frame_curator import tag_files
from custom_components.frame_curator.primary_metadata import metadata_connection

from .test_inbox_coordination import READY, call, provision_gate, setup_actions
from .test_local_import import prepare
from .test_tag_files import mock_case_insensitive_lookup

TAG_BYTES = b'{"tags":["  Land Scape ", "WINTER", "land  scape"]}'
OTHER_TAG_BYTES = b'{"tags":["other"]}'
AI_RESULT = {"tags": ["nature"], "description": "Trees"}


def _image(path, color="red"):
    Image.new("RGB", (4, 3), color).save(path)
    return path.read_bytes()


def _sidecar(image):
    return image.with_name(image.name + ".tags.json")


def _change_with_preserved_mtime(path, data, replace_entry):
    before = path.lstat()
    if replace_entry:
        new = path.with_name(".replacement")
        new.write_bytes(data)
        new.replace(path)
    else:
        path.write_bytes(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.lstat()
    assert os.path.samestat(before, after) is not replace_entry
    assert after.st_mtime_ns == before.st_mtime_ns
    assert after.st_size == before.st_size


def _attach_analyzer(curator, *, response=None, side_effect=None):
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value=response, side_effect=side_effect))
    curator._build_analyzer = lambda: (analyzer, "key", None)


def _row(api):
    with api._get_db() as conn:
        return dict(conn.execute("SELECT * FROM local_art").fetchone())


async def test_inbox_duplicate_can_restore_an_explicitly_supplied_tag(hass, tmp_path):
    from custom_components.frame_curator import library_db

    curator, api, inbox, library = await prepare(hass, tmp_path)
    original = library / "original.png"
    data = _image(original)
    await api.async_add_local_art(str(original), "trees,collection", "Original", 4, 3, len(data),
                                  specified_tags="collection,winter")
    with api._get_db(write=True) as conn:
        row = conn.execute("SELECT rowid, * FROM local_art").fetchone()
        assert library_db.update_specified_tags(conn, row, [], ["collection"])
    before = _row(api)
    for filename, sidecar, expected in (
        ("copy.png", b'{"tags":["winter"]}', "winter,trees"),
        ("another.png", b'{"tags":["collection","gallery"]}', "winter,collection,gallery,trees"),
    ):
        duplicate = inbox / filename
        duplicate.write_bytes(data)
        _sidecar(duplicate).write_bytes(sidecar)
        _attach_analyzer(curator, side_effect=AssertionError("A duplicate needs no AI analysis"))
        result = await curator.async_process_inbox()
        assert (result["count"], result["merged_duplicates"], result["skipped"]) == (1, 1, 0)
        assert not duplicate.exists()
        assert not _sidecar(duplicate).exists()
        assert _row(api)["tags"] == expected
    assert _row(api)["revision"] > before["revision"]
    assert _row(api)["suppressed_tags"] == ""
    assert _row(api)["ai_tags"] == "trees,collection"
    assert _row(api)["description"] == "Original"
    assert list(library.iterdir()) == [original]
    assert original.read_bytes() == data


async def test_inbox_does_not_trust_a_stale_digest_or_reuse_a_tombstone(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    original = library / "original.png"
    data = _image(original)
    await api.async_add_local_art(str(original), "", "", 4, 3, len(data))
    with api._get_db(write=True) as conn:
        conn.execute("UPDATE local_art SET sha256=?", (hashlib.sha256(data).hexdigest(),))
    _image(original, "blue")

    duplicate = inbox / original.name
    duplicate.write_bytes(data)
    assert (await curator.async_process_inbox())["count"] == 1
    assert (library / "original_1.png").read_bytes() == data
    with api._get_db(write=True) as conn:
        conn.execute("DELETE FROM local_art WHERE name='original_1.png'")
    # An unregistered file with a tombstone is not a duplicate target.
    (inbox / "fresh.png").write_bytes(data)
    assert (await curator.async_process_inbox())["count"] == 1
    assert (library / "fresh.png").read_bytes() == data


async def test_failed_duplicate_tag_commit_leaves_both_inbox_files_for_retry(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    original = library / "original.png"
    data = _image(original)
    await api.async_add_local_art(str(original), "", "", 4, 3, len(data))
    duplicate = inbox / "copy.png"
    duplicate.write_bytes(data)
    _sidecar(duplicate).write_bytes(TAG_BYTES)
    with metadata_connection(api.local_db_path, "rw") as conn:
        conn.execute(
            "CREATE TRIGGER fail_tag_edit BEFORE UPDATE OF specified_tags ON local_art "
            "BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END"
        )

    assert await curator.async_process_inbox() == {"count": 0, "skipped": 1}
    assert duplicate.read_bytes() == original.read_bytes() == data
    assert _sidecar(duplicate).read_bytes() == TAG_BYTES
    assert _row(api)["specified_tags"] == ""


@pytest.mark.parametrize("race", [
    "late_sidecar", "unreadable_target", "claim_unavailable",
    "claimed_image_changed", "rollback_link_failed",
])
async def test_duplicate_merge_preserves_the_original_inbox_pair_when_uncertain(hass, tmp_path, monkeypatch, race):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    original = library / "original.png"
    data = _image(original)
    await api.async_add_local_art(str(original), "", "", 4, 3, len(data), specified_tags="winter")
    duplicate = inbox / "copy.png"
    duplicate.write_bytes(data)
    sidecar = _sidecar(duplicate)
    if race != "late_sidecar":
        sidecar.write_bytes(TAG_BYTES)

    open_file = curator_module.open_regular_local_file
    rename = Path.rename
    link = os.link
    links = 0

    def read(path, *args, **kwargs):
        if race == "unreadable_target" and path == original:
            raise OSError(errno.EIO, "Cannot read the candidate")
        return open_file(path, *args, **kwargs)

    def rename_source(path, target):
        moved = rename(path, target)
        if race == "late_sidecar" and path == duplicate:
            sidecar.write_bytes(TAG_BYTES)
        if race == "claimed_image_changed" and path == sidecar:
            _image(target.parent / duplicate.name, "blue")
        return moved

    def unavailable(*args, **kwargs):
        raise OSError(errno.ENOSPC, "Cannot claim the source pair")

    def fail_second_link(*args, **kwargs):
        nonlocal links
        links += 1
        if links == 2:
            raise OSError(errno.EIO, "Cannot restore both files")
        return link(*args, **kwargs)

    monkeypatch.setattr(curator_module, "open_regular_local_file", read)
    monkeypatch.setattr(Path, "rename", rename_source)
    if race == "claim_unavailable":
        monkeypatch.setattr(curator_module, "mkdtemp", unavailable)
    if race == "rollback_link_failed":
        monkeypatch.setattr(os, "link", fail_second_link)
        with metadata_connection(api.local_db_path, "rw") as conn:
            conn.execute(
                "CREATE TRIGGER fail_tag_edit BEFORE UPDATE OF specified_tags ON local_art "
                "BEGIN SELECT RAISE(ABORT, 'fixture write failure'); END"
            )
    if race == "claimed_image_changed":
        with api._get_db(write=True) as conn:
            conn.execute("UPDATE local_art SET suppressed_tags='land scape'")

    summary = await curator.async_process_inbox()
    assert summary == {"count": 0, "skipped": 1}
    if race != "claimed_image_changed":
        assert any(
            photo.read_bytes() == data and _sidecar(photo).is_file() and _sidecar(photo).read_bytes() == TAG_BYTES
            for photo in inbox.rglob("copy.png")
        )
    if race in ("claim_unavailable", "claimed_image_changed", "rollback_link_failed"):
        assert _row(api)["specified_tags"] == "winter"
    if race == "claimed_image_changed":
        assert _row(api)["suppressed_tags"] == "land scape"
    if race == "rollback_link_failed":
        assert not duplicate.exists()
        assert not sidecar.exists()


@pytest.fixture(params=["inbox", "library"])
async def import_image(request, hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    dest = library / "art.png"
    source = inbox / "art.png" if request.param == "inbox" else dest
    perform = curator.async_process_inbox if source != dest else curator.async_sync_library
    return curator, api, source, dest, perform


@pytest.mark.parametrize(
    ("content", "specified", "combined"),
    [(TAG_BYTES, "land scape,winter", "land scape,winter,nature"), (b'{"tags":[]}', "", "nature"), (None, "", "nature")],
    ids=["specified-and-ai", "empty-tag-file", "no-tag-file"],
)
@pytest.mark.parametrize("extension", [".png", ".bmp"])
async def test_import_saves_separate_tags_and_ai_metadata(import_image, content, specified, combined, extension):
    curator, api, source, dest, perform = import_image
    source, dest = source.with_suffix(extension), dest.with_suffix(extension)
    original = _image(source)
    if content is not None:
        _sidecar(source).write_bytes(content)
    _attach_analyzer(curator, response=AI_RESULT)
    result = await perform()
    assert result.get("count", result.get("added")) == 1
    assert dest.read_bytes() == original
    if source != dest:
        assert not source.exists()
    assert not _sidecar(source).exists()
    assert not _sidecar(dest).exists()
    row = _row(api)
    assert row["specified_tags"] == specified
    assert row["ai_tags"] == "nature"
    assert row["tags"] == combined
    assert row["description"] == "Trees"
    assert row["ai_tagged_at"] == row["processed_at"]
    datetime.fromisoformat(row["ai_tagged_at"])


@pytest.mark.parametrize("invalid", [b'{"tags":["landscape",null]}', b'{"tags":["\\u200b"]}'])
async def test_invalid_file_survives_import_and_does_not_block_ai(import_image, caplog, invalid):
    curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(invalid)
    _attach_analyzer(curator, response=AI_RESULT)
    result = await perform()
    assert result.get("count", result.get("added")) == 1
    assert dest.read_bytes() == original
    assert _sidecar(source).read_bytes() == invalid
    row = _row(api)
    assert row["specified_tags"] == ""
    assert row["tags"] == row["ai_tags"] == "nature"
    assert row["description"] == "Trees"
    assert row["ai_tagged_at"] == row["processed_at"]
    assert any("tag file" in record.message.lower() and source.name in record.message for record in caplog.records)


async def test_ai_failure_leaves_pair_untouched(import_image):
    curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    _attach_analyzer(curator, response={"error": "Try again"})
    result = await perform()
    assert result["skipped"] == 1
    assert source.read_bytes() == original
    assert _sidecar(source).read_bytes() == TAG_BYTES
    if source != dest:
        assert not dest.exists()
        assert not _sidecar(dest).exists()
    assert await api.async_get_local_art_paths() == []


async def test_failed_save_leaves_pair_for_sync(import_image):
    curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)

    async def fail_save(**kwargs):
        assert Path(kwargs["file_path"]) == dest
        assert dest.read_bytes() == original
        assert _sidecar(dest).read_bytes() == TAG_BYTES
        raise OSError("database unavailable")

    with patch.object(api, "async_add_local_art", side_effect=fail_save):
        assert (await perform())["skipped"] == 1
    assert dest.read_bytes() == original
    assert _sidecar(dest).read_bytes() == TAG_BYTES
    assert await api.async_get_local_art_paths() == []
    assert (await curator.async_sync_library())["added"] == 1
    assert not _sidecar(dest).exists()
    assert _row(api)["specified_tags"] == "land scape,winter"
    assert dest.read_bytes() == original


async def test_sync_without_ai_does_not_add_a_cut_off_photo(import_image):
    curator, api, _source, dest, _perform = import_image
    whole = BytesIO()
    Image.effect_noise((900, 600), 60).convert("RGB").save(whole, "JPEG")
    dest.write_bytes(whole.getvalue()[:-4096])
    curator._build_analyzer = lambda: (None, None, None)

    result = await curator.async_sync_library()

    assert (result["added"], result["skipped"]) == (0, 1)
    assert await api.async_get_local_art_paths() == []
    dest.write_bytes(whole.getvalue())
    assert (await curator.async_sync_library())["added"] == 1


@pytest.mark.parametrize("coordinated", [False, True])
@pytest.mark.parametrize("scenario", ["tagged", "tagged-collision", "placeholder-collision"])
async def test_inbox_accepts_post_close_and_rename_timestamp_changes(
    hass, tmp_path, monkeypatch, coordinated, scenario,
):
    if coordinated:
        gate = provision_gate(tmp_path)
        _entry, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    else:
        curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    first = library / source.name
    late_image = scenario.endswith("-collision")
    tagged = scenario != "placeholder-collision"
    dest = library / ("art_1.png" if late_image else source.name)
    original = _image(source)
    if tagged:
        _sidecar(source).write_bytes(TAG_BYTES)
    blocker = b"late unrelated image"
    changed = set()
    open_path, rename = Path.open, Path.rename

    def advance_mtime(path, before):
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000_000))
        after = path.lstat()
        assert os.path.samestat(before, after) and before.st_size == after.st_size
        assert before.st_mtime_ns != after.st_mtime_ns

    @contextmanager
    def change_after_close(path, *args, **kwargs):
        with open_path(path, *args, **kwargs) as handle:
            yield handle
            before = os.fstat(handle.fileno())
        advance_mtime(path, before)
        changed.add(path)
        if late_image and path == _sidecar(first):
            first.write_bytes(blocker)

    def open_with_drift(path, mode="r", *args, **kwargs):
        if path.parent == library and mode == "xb":
            return change_after_close(path, mode, *args, **kwargs)
        return open_path(path, mode, *args, **kwargs)

    def rename_with_drift(path, target):
        before = path.lstat()
        result = rename(path, target)
        advance_mtime(target, before)
        return result

    monkeypatch.setattr(Path, "open", open_with_drift)
    monkeypatch.setattr(Path, "rename", rename_with_drift)
    if coordinated:
        await call(hass, "process_inbox")
        assert (gate / "gate.state").read_bytes() == READY
    else:
        assert (await curator.async_process_inbox())["count"] == 1

    assert dest in changed and _sidecar(dest) in changed
    assert dest.read_bytes() == original
    assert _row(api)["specified_tags"] == ("land scape,winter" if tagged else "")
    assert set(library.iterdir()) == ({first, dest} if late_image else {dest})
    assert not list(inbox.iterdir())
    if late_image:
        assert first.read_bytes() == blocker


@pytest.mark.parametrize("change", ["timestamp-only", "same-size-rewrite", "same-bytes-replacement"])
async def test_sync_consumes_only_exact_sidecar_after_rename(hass, tmp_path, monkeypatch, change):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    image = library / "art.png"
    original = _image(image)
    sidecar = _sidecar(image)
    tag_data = b'{"tags":["winter"]}'
    sidecar.write_bytes(tag_data)
    replacement = b'{"tags":["summer"]}' if change == "same-size-rewrite" else tag_data
    rename = Path.rename

    def rename_sidecar(path, target):
        before = path.lstat()
        result = rename(path, target)
        if path == sidecar and change == "timestamp-only":
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000_000))
        elif path == sidecar:
            _change_with_preserved_mtime(target, replacement, change == "same-bytes-replacement")
        return result

    monkeypatch.setattr(Path, "rename", rename_sidecar)
    assert (await curator.async_sync_library())["added"] == 1
    assert image.read_bytes() == original
    assert _row(api)["specified_tags"] == "winter"
    if change == "same-size-rewrite":
        assert sidecar.read_bytes() == replacement
    else:
        assert not sidecar.exists()
    assert not list(library.glob(".frame-curator-*"))


@pytest.mark.parametrize("replace_entry", [False, True], ids=["same-size-rewrite", "same-bytes-replacement"])
async def test_inbox_refuses_changed_source_during_claim(hass, tmp_path, monkeypatch, replace_entry):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    changed = original if replace_entry else original[:-1] + bytes([original[-1] ^ 1])
    rename = Path.rename

    def rewrite_during_claim(path, target):
        result = rename(path, target)
        if path == source:
            _change_with_preserved_mtime(target, changed, replace_entry)
        return result

    monkeypatch.setattr(Path, "rename", rewrite_during_claim)
    summary = await curator.async_process_inbox()
    if replace_entry:
        assert summary == {"count": 1, "skipped": 0}
        assert (library / "art.png").read_bytes() == original and not list(inbox.iterdir())
        return
    assert summary["skipped"] == 1
    assert not source.exists() and not _sidecar(source).exists()
    [saved_claim] = [
        path for path in inbox.glob(".frame-curator-*/art.png")
        if not path.parent.name.startswith(".frame-curator-recovery-")
    ]
    assert saved_claim.read_bytes() == changed
    assert not _sidecar(saved_claim).exists()
    [recovery] = inbox.glob(".frame-curator-recovery-*/art.png")
    assert recovery.read_bytes() == original
    assert _sidecar(recovery).read_bytes() == TAG_BYTES
    assert not list(library.iterdir())
    assert await api.async_get_local_art_paths() == []


@pytest.mark.parametrize("replace_entry", [False, True], ids=["same-size-rewrite", "same-bytes-replacement"])
async def test_inbox_checks_bytes_of_its_copy_after_writer_close(hass, tmp_path, monkeypatch, replace_entry):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source, dest = inbox / "art.png", library / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    changed = original if replace_entry else original[:-1] + bytes([original[-1] ^ 1])
    open_path = Path.open

    @contextmanager
    def change_after_close(path, mode, *args, **kwargs):
        with open_path(path, mode, *args, **kwargs) as handle:
            yield handle
        _change_with_preserved_mtime(path, changed, replace_entry)

    def open_with_change(path, mode="r", *args, **kwargs):
        if path == dest and mode == "xb":
            return change_after_close(path, mode, *args, **kwargs)
        return open_path(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_with_change)
    summary = await curator.async_process_inbox()
    if replace_entry:
        assert summary == {"count": 1, "skipped": 0}
        assert dest.read_bytes() == original and not list(inbox.iterdir())
        return
    assert summary["skipped"] == 1
    assert source.read_bytes() == original
    assert _sidecar(source).read_bytes() == TAG_BYTES
    assert not list(library.iterdir())
    assert await api.async_get_local_art_paths() == []


@pytest.mark.parametrize("replace_entry", [False, True], ids=["same-size-rewrite", "same-bytes-replacement"])
async def test_inbox_does_not_retry_collision_if_rollback_sidecar_changes(hass, tmp_path, monkeypatch, replace_entry):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source, dest = inbox / "art.png", library / "art.png"
    dest_tag = _sidecar(dest)
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    changed = TAG_BYTES if replace_entry else TAG_BYTES.replace(b"WINTER", b"SUMMER")
    blocker = b"late unrelated image"
    open_path, rename = Path.open, Path.rename

    def open_with_late_collision(path, mode="r", *args, **kwargs):
        if path == dest and mode == "xb":
            dest.write_bytes(blocker)
        return open_path(path, mode, *args, **kwargs)

    def rename_with_changed_sidecar(path, target):
        result = rename(path, target)
        if path == dest_tag:
            _change_with_preserved_mtime(target, changed, replace_entry)
        return result

    monkeypatch.setattr(Path, "open", open_with_late_collision)
    monkeypatch.setattr(Path, "rename", rename_with_changed_sidecar)
    summary = await curator.async_process_inbox()
    if replace_entry:
        assert summary == {"count": 1, "skipped": 0}
        assert {path.name: path.read_bytes() for path in library.iterdir()} == {"art.png": blocker, "art_1.png": original}
        return
    assert summary["skipped"] == 1
    assert source.read_bytes() == original
    assert _sidecar(source).read_bytes() == TAG_BYTES
    assert dest.read_bytes() == blocker
    assert dest_tag.read_bytes() == changed
    assert set(library.iterdir()) == {dest, dest_tag}
    assert await api.async_get_local_art_paths() == []


@pytest.mark.parametrize("replacement", ["image", "tag file"])
async def test_replacement_during_ai_is_left_for_retry(import_image, replacement):
    curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)

    async def analyze(*args, **kwargs):
        if replacement == "image":
            new = source.with_name("new.png")
            _image(new, "blue")
            new.replace(source)
        else:
            new = source.with_name("new.json")
            new.write_bytes(b'{"tags":["replacement"]}')
            new.replace(_sidecar(source))
        return AI_RESULT

    _attach_analyzer(curator, side_effect=analyze)
    assert (await perform())["skipped"] == 1
    assert (source.read_bytes() == original) is (replacement == "tag file")
    assert _sidecar(source).read_bytes() == (TAG_BYTES if replacement == "image" else b'{"tags":["replacement"]}')
    if source != dest:
        assert not dest.exists()
        assert not _sidecar(dest).exists()
    assert await api.async_get_local_art_paths() == []


async def test_image_replacement_while_reading_tags_is_left_for_retry(import_image, monkeypatch):
    _curator, api, source, dest, perform = import_image
    _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    new = source.with_name("replacement")
    with new.open("wb") as handle:
        Image.new("RGB", (4, 3), "blue").save(handle, format="PNG")
    replaced_bytes = new.read_bytes()
    read_tags = curator_module.read_tag_file_snapshot

    def read_and_replace(hass, path):
        result = read_tags(hass, path)
        new.replace(source)
        return result

    monkeypatch.setattr(curator_module, "read_tag_file_snapshot", read_and_replace)
    assert (await perform())["skipped"] == 1
    assert source.read_bytes() == replaced_bytes
    assert _sidecar(source).read_bytes() == TAG_BYTES
    if source != dest:
        assert not dest.exists()
        assert not _sidecar(dest).exists()
    assert await api.async_get_local_art_paths() == []


@pytest.mark.parametrize("replacement", ["image", "tag file"])
async def test_cleanup_keeps_only_a_replaced_sidecar_after_commit(import_image, replacement):
    _curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    real_save = api.async_add_local_art

    async def save_then_replace(**kwargs):
        await real_save(**kwargs)
        if replacement == "image":
            new = dest.with_name("new.png")
            _image(new, "blue")
            new.replace(dest)
        else:
            new = dest.with_name("new.json")
            new.write_bytes(OTHER_TAG_BYTES)
            new.replace(_sidecar(dest))

    with patch.object(api, "async_add_local_art", side_effect=save_then_replace):
        assert (await perform())["skipped"] == 0
    assert _sidecar(dest).exists() is (replacement == "tag file")
    assert _row(api)["specified_tags"] == "land scape,winter"
    assert (dest.read_bytes() == original) is (replacement == "tag file")
    if source != dest:
        assert not list(source.parent.iterdir())


async def test_inbox_renames_pair_without_overwriting_any_existing_name(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    orphan = _sidecar(library / "art.png")
    orphan.symlink_to(library / "missing.json")
    occupied = library / "art_1.png"
    kept_bytes = _image(occupied, "blue")
    dest = library / "art_2.png"
    real_save = api.async_add_local_art

    async def save(**kwargs):
        assert Path(kwargs["file_path"]) == dest
        assert _sidecar(dest).read_bytes() == TAG_BYTES
        await real_save(**kwargs)

    with patch.object(api, "async_add_local_art", side_effect=save):
        assert (await curator.async_process_inbox())["count"] == 1
    assert dest.read_bytes() == original
    assert not _sidecar(dest).exists()
    assert not source.exists()
    assert not _sidecar(source).exists()
    assert orphan.is_symlink()
    assert occupied.read_bytes() == kept_bytes


async def test_inbox_failed_image_removal_keeps_original_pair(hass, tmp_path, monkeypatch):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    rename = Path.rename

    def fail_rename(path, target):
        if path == source:
            raise PermissionError("cannot remove source image")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_rename)
    assert (await curator.async_process_inbox())["skipped"] == 1
    assert source.read_bytes() == original
    assert _sidecar(source).read_bytes() == TAG_BYTES
    assert list(library.iterdir()) == []
    assert await api.async_get_local_art_paths() == []


async def test_inbox_does_not_leave_its_tag_file_next_to_a_replacement_image(hass, tmp_path, monkeypatch):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source, dest = inbox / "art.png", library / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    replacement = library / "replacement"
    replaced_bytes = _image(replacement.with_suffix(".png"), "blue")
    rename = Path.rename

    def replace_during_failed_move(path, target):
        if path == source:
            replacement.with_suffix(".png").replace(dest)
            raise PermissionError("cannot remove source image")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", replace_during_failed_move)
    assert (await curator.async_process_inbox())["skipped"] == 1
    assert source.read_bytes() == original
    assert _sidecar(source).read_bytes() == TAG_BYTES
    assert dest.read_bytes() == replaced_bytes
    assert not _sidecar(dest).exists()
    assert await api.async_get_local_art_paths() == []


async def test_long_image_name_with_no_possible_tag_file_still_imports(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    name = "a" * 250 + ".png"
    original = _image(inbox / name)
    assert (await curator.async_process_inbox())["count"] == 1
    assert (library / name).read_bytes() == original
    assert await api.async_get_local_art_paths() == [str(library / name)]


@pytest.mark.parametrize(
    ("leftover", "consumed"),
    [
        (b'{"tags":["winter"]}', True),
        (b'{"tags":["\\u200bwinter"]}', True),
        (b'{"tags":["\\u200b"]}', False),
        (b'{"tags":[]}', True),
        (b'{"tags":["nature"]}', False),
        (b"bad", False),
    ],
)
async def test_sync_only_cleans_registered_leftovers_already_in_specified_tags(hass, tmp_path, caplog, leftover, consumed):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    image = library / "art.png"
    original = _image(image)
    await api.async_add_local_art(str(image), "nature", "Trees", 4, 3, len(original), specified_tags="winter,landscape")
    before = _row(api)
    _sidecar(image).write_bytes(leftover)
    orphan = library / "missing.png.tags.json"
    orphan.write_bytes(TAG_BYTES)

    assert (await curator.async_sync_library())["added"] == 0
    assert _sidecar(image).exists() is not consumed
    if not consumed:
        assert _sidecar(image).read_bytes() == leftover
    assert orphan.read_bytes() == TAG_BYTES
    assert _row(api) == before
    assert image.read_bytes() == original
    notices = [record for record in caplog.records if "tag file" in record.message.lower() and image.name in record.message]
    assert len(notices) == (0 if consumed else 1)


@pytest.mark.parametrize("alias_in_parent", [False, True], ids=["filename-alias", "parent-alias"])
@pytest.mark.parametrize(
    "tag_bytes", [None, b'{"tags":["winter"]}', TAG_BYTES], ids=["no-sidecar", "matching-sidecar", "unmatched-sidecar"],
)
@pytest.mark.parametrize("coordinated", [
    False, pytest.param(True, marks=pytest.mark.skipif(sys.platform != "linux", reason="Linux flock coordination")),
], ids=["uncoordinated", "coordinated"])
async def test_sync_treats_case_alias_as_registered(hass, tmp_path, monkeypatch, alias_in_parent, tag_bytes, coordinated):
    if coordinated:
        gate = provision_gate(tmp_path)
        _, api, _inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    else:
        curator, api, _inbox, library = await prepare(hass, tmp_path)
    actual = library / "art.png"
    registered = tmp_path / "Library" / actual.name if alias_in_parent else library / "Art.png"
    db_key = f"{registered.parent}/./{registered.name}" if coordinated else str(registered)
    original = _image(actual)
    await api.async_add_local_art(db_key, "nature", "Trees", 4, 3, len(original), specified_tags="winter")
    before = _row(api)
    if tag_bytes is not None:
        _sidecar(actual).write_bytes(tag_bytes)
    mock_case_insensitive_lookup(monkeypatch, registered, actual)
    if alias_in_parent:
        mock_case_insensitive_lookup(monkeypatch, registered.parent, library)
        scandir = os.scandir
        monkeypatch.setattr(os, "scandir", lambda path: scandir(library if path == registered.parent else path))

    analyzer = AsyncMock(return_value=AI_RESULT)
    if coordinated:
        monkeypatch.setattr(
            curator_module.ContentCurator, "_build_analyzer", lambda _: (SimpleNamespace(analyze_image=analyzer), "key", None),
        )
        await call(hass, "sync_library")
        assert (gate / "gate.state").read_bytes() == READY
    else:
        curator._build_analyzer = lambda: (SimpleNamespace(analyze_image=analyzer), "key", None)
        result = await curator.async_sync_library()
        assert result["added"] == result["skipped"] == result["stale_removed"] == 0
    if tag_bytes == TAG_BYTES:
        assert _sidecar(actual).read_bytes() == tag_bytes
    else:
        assert not _sidecar(actual).exists()
    analyzer.assert_not_awaited()
    assert await api.async_get_local_art_paths() == [db_key]
    assert _row(api) == before
    assert actual.read_bytes() == original


@pytest.mark.parametrize("unstable_during_scan", [True, False], ids=["during-scan", "during-cleanup"])
async def test_sync_retries_unstable_registered_case_alias(hass, tmp_path, monkeypatch, unstable_during_scan):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    actual, registered = library / "art.png", library / "Art.png"
    original = _image(actual)
    await api.async_add_local_art(str(registered), "nature", "Trees", 4, 3, len(original), specified_tags="winter")
    before = _row(api)
    sidecar = _sidecar(actual)
    tag_bytes = b'{"tags":["winter"]}'
    sidecar.write_bytes(tag_bytes)
    mock_case_insensitive_lookup(monkeypatch, registered, actual)

    lstat, lexists = Path.lstat, os.path.lexists
    version_unstable = unstable_during_scan

    def mark_leftover(path):
        nonlocal version_unstable
        if path == sidecar:
            version_unstable = True
        return lexists(path)

    def changing_alias_version(path):
        version = lstat(path)
        if path != registered or not version_unstable:
            return version
        return os.stat_result(tuple(version), {
            "st_mtime_ns": version.st_mtime_ns,
            "st_ctime_ns": version.st_ctime_ns + 1,
        })

    analyzer = AsyncMock(return_value=AI_RESULT)
    curator._build_analyzer = lambda: (SimpleNamespace(analyze_image=analyzer), "key", None)
    with monkeypatch.context() as unstable:
        unstable.setattr(Path, "lstat", changing_alias_version)
        unstable.setattr(os.path, "lexists", mark_leftover)
        result = await curator.async_sync_library()

    analyzer.assert_not_awaited()
    assert result["added"] == result["stale_removed"] == 0
    assert sidecar.read_bytes() == tag_bytes
    assert await api.async_get_local_art_paths() == [str(registered)]
    assert _row(api) == before

    assert (await curator.async_sync_library())["added"] == 0
    analyzer.assert_not_awaited()
    assert not sidecar.exists()
    assert _row(api) == before
    assert actual.read_bytes() == original


@pytest.mark.parametrize(
    ("stage", "changed_path"),
    [
        ("lookup", "candidate"), ("lookup", "registered"),
        ("handoff", "candidate"), ("handoff", "registered"),
        ("after-ai", "registered"),
    ],
)
async def test_sync_defers_case_variant_that_changes_before_import(hass, tmp_path, monkeypatch, stage, changed_path):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    actual, registered = library / "art.png", library / "Art.png"
    original = _image(actual)
    if registered.exists():
        pytest.skip("requires case-sensitive filesystem to simulate case-folding lookup")
    if stage == "handoff" or changed_path == "registered":
        _image(registered, "green")
    replacement = tmp_path / "replacement.png"
    new_bytes = _image(replacement, "blue")
    await api.async_add_local_art(str(registered), "nature", "Trees", 4, 3, len(original), specified_tags="winter")
    before = _row(api)
    sidecar = _sidecar(actual)
    tag_bytes = b'{"tags":["winter"]}'
    sidecar.write_bytes(tag_bytes)
    mock_case_insensitive_lookup(monkeypatch, registered, actual)

    changed = False

    def change_file():
        nonlocal changed
        if changed_path == "candidate":
            replacement.replace(actual)
        else:
            registered.unlink()
        changed = True

    lstat = Path.lstat

    def change_during_lookup(path):
        if path != registered or changed:
            return lstat(path)
        if changed_path == "candidate":
            change_file()
            return lstat(path)
        before_change = lstat(path)
        change_file()
        return before_change

    async def analyze(*_args, **_kwargs):
        if stage == "after-ai":
            change_file()
        return AI_RESULT

    analyze_image = AsyncMock(side_effect=analyze)

    class Analyzer:
        @property
        def max_image_bytes(self):
            if stage == "handoff" and not changed:
                change_file()
            return curator_module.DEFAULT_MAX_IMAGE_BYTES

    analyzer = Analyzer()
    analyzer.analyze_image = analyze_image
    curator._build_analyzer = lambda: (analyzer, "key", None)
    with monkeypatch.context() as unstable:
        if stage == "lookup":
            unstable.setattr(Path, "lstat", change_during_lookup)
        result = await curator.async_sync_library()

    assert changed
    ai_calls = int(stage == "after-ai")
    assert (analyze_image.await_count, result["added"], sidecar.exists()) == (ai_calls, 0, True)
    assert sidecar.read_bytes() == tag_bytes
    assert await api.async_get_local_art_paths() == [str(registered)]
    assert _row(api) == before
    assert actual.read_bytes() == (new_bytes if changed_path == "candidate" else original)

    # A stable retry either imports the independent candidate or cleans the alias.
    expected_imports = int(stage == "handoff" and changed_path == "candidate")
    assert (await curator.async_sync_library())["added"] == expected_imports
    assert analyze_image.await_count == ai_calls + expected_imports
    assert not sidecar.exists()


@pytest.mark.parametrize("stage", ["before-read", "before-delete"])
async def test_sync_keeps_registered_alias_sidecar_after_replacement(hass, tmp_path, monkeypatch, stage):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    actual, registered = library / "art.png", library / "Art.png"
    original = _image(actual)
    replacement = tmp_path / "replacement.png"
    new_bytes = _image(replacement, "blue")
    await api.async_add_local_art(str(registered), "nature", "Trees", 4, 3, len(original), specified_tags="winter")
    sidecar = _sidecar(actual)
    tag_bytes = b'{"tags":["winter"]}'
    sidecar.write_bytes(tag_bytes)
    mock_case_insensitive_lookup(monkeypatch, registered, actual)
    lexists = os.path.lexists
    get_tags = api.async_get_local_art_specified_tags

    def replace_after_scan(path):
        present = lexists(path)
        if path == sidecar:
            replacement.replace(actual)
        return present

    async def replace_before_delete(path):
        tags = await get_tags(path)
        replacement.replace(registered)
        return tags

    if stage == "before-read":
        monkeypatch.setattr(os.path, "lexists", replace_after_scan)
    else:
        monkeypatch.setattr(api, "async_get_local_art_specified_tags", replace_before_delete)

    assert (await curator.async_sync_library())["added"] == 0
    assert not replacement.exists()
    assert sidecar.read_bytes() == tag_bytes
    assert await api.async_get_local_art_paths() == [str(registered)]
    assert (actual if stage == "before-read" else registered).read_bytes() == new_bytes


async def test_sync_requires_both_spellings_to_be_visible_to_import_a_case_variant(hass, tmp_path, monkeypatch):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    registered, incoming = library / "Art.png", library / "art.png"
    original = _image(registered)
    if incoming.exists():
        pytest.skip("requires a case-sensitive filesystem")
    incoming.hardlink_to(registered)
    await api.async_add_local_art(str(registered), "nature", "Trees", 4, 3, len(original), specified_tags="winter")
    sidecar = _sidecar(incoming)
    sidecar.write_bytes(TAG_BYTES)
    has_exact_entry_name = curator_module.has_exact_entry_name

    def candidate_no_longer_listed(path):
        return path != incoming and has_exact_entry_name(path)

    monkeypatch.setattr(curator_module, "has_exact_entry_name", candidate_no_longer_listed)
    analyzer = AsyncMock(return_value=AI_RESULT)
    curator._build_analyzer = lambda: (SimpleNamespace(analyze_image=analyzer), "key", None)

    result = await curator.async_sync_library()
    assert (analyzer.await_count, result["added"], sidecar.exists()) == (0, 0, True)
    assert sidecar.read_bytes() == TAG_BYTES
    assert await api.async_get_local_art_paths() == [str(registered)]


@pytest.mark.parametrize("hard_link", [False, True], ids=["separate-files", "hard-links"])
async def test_sync_imports_distinct_entries_with_case_variant_names(hass, tmp_path, hard_link):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    registered, incoming = library / "Art.png", library / "art.png"
    original = _image(registered)
    if incoming.exists():
        pytest.skip("requires a case-sensitive filesystem")
    if hard_link:
        incoming.hardlink_to(registered)
        incoming_bytes = original
    else:
        incoming_bytes = _image(incoming, "blue")
    await api.async_add_local_art(str(registered), "nature", "Trees", 4, 3, len(original), specified_tags="winter")
    _sidecar(incoming).write_bytes(TAG_BYTES)
    assert (await curator.async_sync_library())["added"] == 1
    assert registered.read_bytes() == original
    assert incoming.read_bytes() == incoming_bytes
    assert not _sidecar(incoming).exists()
    with api._get_db() as conn:
        assert [tuple(row) for row in conn.execute(
            "SELECT name, specified_tags, ai_tags FROM local_art ORDER BY name"
        )] == [("Art.png", "winter", "nature"), ("art.png", "land scape,winter", "")]


async def test_sync_imports_hard_link_in_distinct_case_variant_directory(hass, tmp_path, monkeypatch):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    other_library = tmp_path / "Library"
    if other_library.exists():
        pytest.skip("requires case-sensitive directory lookup")
    other_library.mkdir()
    registered = other_library / "Art.png"
    linked = other_library / "art.png"
    original = _image(linked)
    incoming = library / linked.name
    incoming.hardlink_to(linked)
    await api.async_add_local_art(str(registered), "nature", "Trees", 4, 3, len(original), specified_tags="winter")
    mock_case_insensitive_lookup(monkeypatch, registered, linked)
    _sidecar(incoming).write_bytes(TAG_BYTES)

    assert (await curator.async_sync_library())["added"] == 1
    assert set(await api.async_get_local_art_paths()) == {str(registered), str(incoming)}
    assert not _sidecar(incoming).exists()
    assert linked.read_bytes() == incoming.read_bytes() == original


async def test_import_with_ai_off_can_be_classified_later(import_image):
    curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(b'{"tags":["winter"]}')
    assert (await perform())["skipped"] == 0
    before = _row(api)
    assert before["tags"] == before["specified_tags"] == "winter"
    assert before["ai_tags"] == ""
    assert before["ai_tagged_at"] is None
    _attach_analyzer(curator, response=AI_RESULT)
    assert await curator.async_tag_untagged() == {"tagged": 1, "skipped": 0}
    after = _row(api)
    assert after["specified_tags"] == "winter"
    assert after["tags"] == "winter,nature"
    assert after["ai_tags"] == "nature"
    datetime.fromisoformat(after["ai_tagged_at"])
    assert not _sidecar(dest).exists()
    assert dest.read_bytes() == original


async def test_sync_database_read_error_preserves_registered_tags_and_unmatched_sidecar(hass, tmp_path):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    image = library / "art.png"
    original = _image(image)
    await api.async_add_local_art(str(image), "legacy", "Existing description", 4, 3, len(original))
    before = _row(api)
    _sidecar(image).write_bytes(TAG_BYTES)
    get_db = api._get_db

    class FailedPathQuery:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args):
            if sql == "SELECT file_path FROM local_art":
                raise sqlite3.OperationalError("database unavailable")
            return self.connection.execute(sql, *args)

    @contextmanager
    def patched_db(*args, **kwargs):
        with get_db(*args, **kwargs) as connection:
            yield FailedPathQuery(connection) if not kwargs.get("write") else connection

    with patch.object(api, "_get_db", side_effect=patched_db):
        result = await curator.async_sync_library()
    assert result["error"]
    assert result["added"] == 0
    assert _row(api) == before
    assert image.read_bytes() == original
    assert _sidecar(image).read_bytes() == TAG_BYTES


async def test_new_import_cannot_replace_a_row_registered_after_scan(import_image):
    curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)

    async def register_during_analysis(*args, **kwargs):
        await api.async_add_local_art(str(dest), "legacy", "Existing description", 4, 3, len(original))
        return AI_RESULT

    _attach_analyzer(curator, side_effect=register_during_analysis)
    assert (await perform())["skipped"] == 1
    assert _row(api)["tags"] == "legacy"
    assert _row(api)["description"] == "Existing description"
    assert source.read_bytes() == original
    assert _sidecar(source).read_bytes() == TAG_BYTES
    if source != dest:
        assert not dest.exists()
        assert not _sidecar(dest).exists()
        assert (await curator.async_sync_library())["added"] == 0
        assert _row(api)["tags"] == "legacy"


@pytest.mark.parametrize("change", ["no-hard-links", "no-exclusive-rename", "new-sidecar", "new-sidecar-no-hard-links"])
async def test_late_conflict_preserves_complete_inbox_pair(hass, tmp_path, monkeypatch, caplog, change):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source, dest = inbox / "art.png", library / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    save = api.async_add_local_art

    async def register_conflict_then_save(**kwargs):
        await save(str(dest), "legacy", "Existing description", 4, 3, len(original))
        if change.startswith("new-sidecar"):
            new = source.with_suffix(".new")
            new.write_bytes(b'{"tags":["replacement"]}')
            new.replace(_sidecar(source))
        await save(**kwargs)

    def unsupported(*args, **kwargs):
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    if change != "new-sidecar":
        monkeypatch.setattr(os, "link", unsupported)
    if change == "no-exclusive-rename":
        monkeypatch.setattr(curator_module, "_rename_noreplace", unsupported)
    with patch.object(api, "async_add_local_art", side_effect=register_conflict_then_save):
        assert (await curator.async_process_inbox())["skipped"] == 1
    assert not dest.exists()
    assert not _sidecar(dest).exists()
    assert _row(api)["tags"] == "legacy"
    if change == "no-hard-links":
        assert source.read_bytes() == original
        assert _sidecar(source).read_bytes() == TAG_BYTES
        assert not list(inbox.glob(".frame-curator-*"))
        assert (await curator.async_process_inbox())["count"] == 1
        assert (library / "art_1.png").read_bytes() == original
        with api._get_db() as conn:
            assert conn.execute("SELECT specified_tags FROM local_art WHERE name='art_1.png'").fetchone()[0] == "land scape,winter"
        return
    [recovered] = inbox.glob(".frame-curator-*/art.png")
    assert recovered.read_bytes() == original
    assert _sidecar(recovered).read_bytes() == TAG_BYTES
    assert str(recovered) in caplog.text
    if change.startswith("new-sidecar"):
        assert _sidecar(source).read_bytes() == b'{"tags":["replacement"]}'
    else:
        public_sidecar_left = _sidecar(source).exists()
        next_bytes = _image(source, "blue")
        assert (await curator.async_process_inbox())["count"] == 1
        imported = library / "art_1.png"
        assert imported.read_bytes() == next_bytes
        with api._get_db() as conn:
            assert conn.execute("SELECT specified_tags FROM local_art WHERE file_path=?", (str(imported),)).fetchone()[0] == ""
        assert not public_sidecar_left
        assert _sidecar(recovered).read_bytes() == TAG_BYTES


@pytest.mark.parametrize("stage", ["move", "registration", "cleanup"])
async def test_inbox_drains_cancelled_import_before_next_image(hass, tmp_path, monkeypatch, stage):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source, dest = inbox / "art.png", library / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    entered, release = asyncio.Event(), asyncio.Event()
    save = api.async_add_local_art
    release_worker = threading.Event()

    async def hold():
        entered.set()
        await release.wait()

    def hold_worker():
        hass.loop.call_soon_threadsafe(entered.set)
        assert release_worker.wait(10)

    if stage == "move":
        move = curator_module._move_import_pair

        def pause_after_move(*args):
            pending = move(*args)
            hold_worker()
            return pending

        monkeypatch.setattr(curator_module, "_move_import_pair", pause_after_move)
    if stage == "cleanup":
        finish = curator_module._finish_inbox_import

        def pause_before_cleanup(*args):
            hold_worker()
            return finish(*args)

        monkeypatch.setattr(curator_module, "_finish_inbox_import", pause_before_cleanup)

    async def save_after_pause(**kwargs):
        if stage == "registration" and not entered.is_set():
            await hold()
        await save(**kwargs)

    with patch.object(api, "async_add_local_art", side_effect=save_after_pause):
        first = asyncio.create_task(curator.async_process_inbox())
        following = None
        try:
            await asyncio.wait_for(entered.wait(), 10)
            first.cancel()
            await asyncio.sleep(0)
            first.cancel()
            await asyncio.sleep(0)
            assert not first.done()
            assert curator_module._curator_lock(hass).locked()

            next_bytes = _image(source, "blue")
            following = asyncio.create_task(curator.async_process_inbox())
            await asyncio.sleep(0)
            assert not following.done()
            release.set()
            release_worker.set()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert (await following)["count"] == 1
        finally:
            release.set()
            release_worker.set()
            await asyncio.gather(*(task for task in (first, following) if task is not None), return_exceptions=True)

    assert dest.read_bytes() == original
    assert (library / "art_1.png").read_bytes() == next_bytes
    assert list(inbox.iterdir()) == []
    assert set(library.iterdir()) == {dest, library / "art_1.png"}
    with api._get_db() as conn:
        assert dict(conn.execute("SELECT name, specified_tags FROM local_art")) == {
            "art.png": "land scape,winter", "art_1.png": ""
        }


@pytest.mark.parametrize("committed", [False, True], ids=["before-commit", "after-commit"])
@pytest.mark.parametrize("replace_tag", [False, True], ids=["original-sidecar", "new-sidecar"])
async def test_internal_registration_cancellation_leaves_one_recoverable_pair(hass, tmp_path, committed, replace_tag):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source, dest = inbox / "art.png", library / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    save = api.async_add_local_art

    async def cancelled_save(**kwargs):
        if committed:
            await save(**kwargs)
        if replace_tag:
            replacement = source.with_suffix(".new")
            replacement.write_bytes(b'{"tags":["replacement"]}')
            replacement.replace(_sidecar(source))
        raise asyncio.CancelledError

    with patch.object(api, "async_add_local_art", side_effect=cancelled_save):
        with pytest.raises(asyncio.CancelledError):
            await curator.async_process_inbox()

    assert dest.read_bytes() == original
    assert not list(inbox.glob(".frame-curator-*"))
    assert set(library.iterdir()) == {dest, _sidecar(dest)}
    assert _sidecar(dest).read_bytes() == TAG_BYTES
    if replace_tag:
        assert _sidecar(source).read_bytes() == b'{"tags":["replacement"]}'
    else:
        assert not _sidecar(source).exists()

    assert (await curator.async_sync_library())["added"] == (0 if committed else 1)
    assert not _sidecar(dest).exists()
    next_bytes = _image(source, "blue")
    assert (await curator.async_process_inbox())["count"] == 1
    assert (library / "art_1.png").read_bytes() == next_bytes
    with api._get_db() as conn:
        assert dict(conn.execute("SELECT name, specified_tags FROM local_art")) == {
            "art.png": "land scape,winter", "art_1.png": "replacement" if replace_tag else ""
        }


@pytest.mark.parametrize("registered_in_library", [True, False], ids=["registered-path", "registered-basename"])
async def test_inbox_reserves_names_of_rows_whose_images_are_missing(hass, tmp_path, registered_in_library):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    registered = (library if registered_in_library else tmp_path / "elsewhere") / source.name
    await api.async_add_local_art(str(registered), "legacy", "Existing description", 4, 3, len(original))
    before = _row(api)

    assert (await curator.async_process_inbox())["count"] == 1

    dest = library / "art_1.png"
    assert dest.read_bytes() == original
    assert not _sidecar(dest).exists()
    assert not source.exists()
    assert not _sidecar(source).exists()
    assert not registered.exists()
    assert not (library / source.name).exists()
    with api._get_db() as conn:
        rows = {row["name"]: dict(row) for row in conn.execute("SELECT * FROM local_art")}
    assert rows["art.png"] == before
    assert rows["art_1.png"]["specified_tags"] == "land scape,winter"


async def test_sync_leaves_pair_when_basename_is_already_registered(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    existing, incoming = inbox / "art.png", library / "art.png"
    _image(existing, "blue")
    original = _image(incoming)
    _sidecar(incoming).write_bytes(TAG_BYTES)
    await api.async_add_local_art(str(existing), "legacy", "Existing description", 4, 3, existing.stat().st_size)
    before = _row(api)

    result = await curator.async_sync_library()
    assert result["added"] == 0
    assert result["skipped"] == 1
    assert await api.async_get_local_art_paths() == [str(existing)]
    assert _row(api) == before
    assert incoming.read_bytes() == original
    assert _sidecar(incoming).read_bytes() == TAG_BYTES


@pytest.mark.parametrize("blocked", ["inbox", "library"])
@pytest.mark.parametrize("tagged", [True, False], ids=["with-tags", "without-tags"])
async def test_inbox_claim_directories_must_exist_before_any_destination_write(hass, tmp_path, monkeypatch, blocked, tagged):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    original = _image(source)
    if tagged:
        _sidecar(source).write_bytes(TAG_BYTES)
    make_claim, open_path = curator_module.mkdtemp, Path.open
    writes = []

    def deny_claim(*args, **kwargs):
        if Path(kwargs["dir"]).name == blocked:
            raise PermissionError("cannot create a claim directory")
        return make_claim(*args, **kwargs)

    def record_destination_write(path, *args, **kwargs):
        if path.parent == library and args == ("xb",):
            writes.append(path)
        return open_path(path, *args, **kwargs)

    monkeypatch.setattr(curator_module, "mkdtemp", deny_claim)
    monkeypatch.setattr(Path, "open", record_destination_write)
    for _ in range(2):
        assert (await curator.async_process_inbox())["skipped"] == 1
    assert list(library.iterdir()) == writes == []
    assert set(inbox.iterdir()) == ({source, _sidecar(source)} if tagged else {source})
    assert source.read_bytes() == original
    if tagged:
        assert _sidecar(source).read_bytes() == TAG_BYTES
    assert await api.async_get_local_art_paths() == []


async def test_inbox_reuses_prepared_claim_directories(hass, tmp_path, monkeypatch):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    make_claim = curator_module.mkdtemp
    parents = []

    def record_claim(*args, **kwargs):
        parents.append(kwargs["dir"])
        return make_claim(*args, **kwargs)

    monkeypatch.setattr(curator_module, "mkdtemp", record_claim)
    assert (await curator.async_process_inbox())["count"] == 1
    assert parents == [inbox, library]
    dest = library / source.name
    assert list(inbox.iterdir()) == []
    assert list(library.iterdir()) == [dest]
    assert dest.read_bytes() == original
    assert _row(api)["specified_tags"] == "land scape,winter"


async def test_tag_disappearance_between_stat_and_directory_scan_retries_pair(import_image, monkeypatch):
    _curator, api, source, dest, perform = import_image
    original = _image(source)
    sidecar = _sidecar(source)
    sidecar.write_bytes(TAG_BYTES)
    scanned = tag_files.has_exact_entry_name

    def remove_before_scan(path):
        path.unlink(missing_ok=True)
        return scanned(path)

    with monkeypatch.context() as scoped:
        scoped.setattr(tag_files, "has_exact_entry_name", remove_before_scan)
        assert (await perform())["skipped"] == 1
    assert await api.async_get_local_art_paths() == []
    assert source.read_bytes() == original
    assert not sidecar.exists()
    if source != dest:
        assert not dest.exists()

    sidecar.write_bytes(TAG_BYTES)
    assert (await perform())["skipped"] == 0
    assert dest.read_bytes() == original
    assert _row(api)["specified_tags"] == "land scape,winter"


async def test_tag_replacement_during_read_leaves_pair_for_retry(import_image, monkeypatch):
    _curator, api, source, dest, perform = import_image
    original = _image(source)
    sidecar = _sidecar(source)
    sidecar.write_bytes(TAG_BYTES)
    replacement = sidecar.with_suffix(".new")
    newer = b'{"tags":["replacement"]}'
    replacement.write_bytes(newer)
    open_file = tag_files.open_regular_local_file

    def open_and_replace(path):
        handle = open_file(path)
        if replacement.exists():
            replacement.replace(sidecar)
        return handle

    monkeypatch.setattr(tag_files, "open_regular_local_file", open_and_replace)
    assert (await perform())["skipped"] == 1
    assert source.read_bytes() == original
    assert sidecar.read_bytes() == newer
    assert await api.async_get_local_art_paths() == []
    assert (await perform())["skipped"] == 0
    assert dest.read_bytes() == original
    assert _row(api)["specified_tags"] == "replacement"
    assert not _sidecar(dest).exists()


async def test_wrong_case_sidecar_is_ignored_on_casefolded_lookup(import_image, monkeypatch):
    curator, api, source, dest, perform = import_image
    original = _image(source)
    wrong_case = _sidecar(source).with_suffix(".JSON")
    wrong_case.write_bytes(TAG_BYTES)
    mock_case_insensitive_lookup(monkeypatch, _sidecar(source), wrong_case)
    assert (await perform())["skipped"] == 0
    assert _row(api)["specified_tags"] == ""
    assert dest.read_bytes() == original
    assert wrong_case.read_bytes() == TAG_BYTES
    await curator.async_sync_library()
    assert wrong_case.read_bytes() == TAG_BYTES


async def test_sync_does_not_clean_a_matching_wrong_case_sidecar(hass, tmp_path, monkeypatch):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    image = library / "art.png"
    original = _image(image)
    await api.async_add_local_art(str(image), "", "", 4, 3, len(original), specified_tags="winter")
    wrong_case = _sidecar(image).with_suffix(".JSON")
    wrong_case.write_bytes(b'{"tags":["winter"]}')
    mock_case_insensitive_lookup(monkeypatch, _sidecar(image), wrong_case)

    assert (await curator.async_sync_library())["added"] == 0
    assert wrong_case.read_bytes() == b'{"tags":["winter"]}'
    assert image.read_bytes() == original


def _replace_at_removal(monkeypatch, target, replacement):
    """Change the public name at the first attempt to remove or claim it."""
    unlink, rename = Path.unlink, Path.rename

    def swap(path):
        if path == target and replacement.exists():
            replacement.replace(target)

    def unlink_after_swap(path, *args, **kwargs):
        swap(path)
        return unlink(path, *args, **kwargs)

    def rename_after_swap(path, dest):
        swap(path)
        return rename(path, dest)

    monkeypatch.setattr(Path, "unlink", unlink_after_swap)
    monkeypatch.setattr(Path, "rename", rename_after_swap)


async def test_cleanup_preserves_sidecar_replaced_at_public_name(import_image, monkeypatch):
    _curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    replacement = dest.with_suffix(".replacement")
    newer = b'{"tags":["replacement"]}'
    replacement.write_bytes(newer)
    _replace_at_removal(monkeypatch, _sidecar(dest), replacement)
    assert (await perform())["skipped"] == 0
    assert dest.read_bytes() == original
    assert _row(api)["specified_tags"] == "land scape,winter"
    assert _sidecar(dest).read_bytes() == newer


@pytest.mark.parametrize("obstacle", ["new-public-file", "hard-links-unsupported", "rename-also-unsupported"])
async def test_cleanup_preserves_a_replacement_claim(import_image, monkeypatch, caplog, obstacle):
    _curator, api, source, dest, perform = import_image
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    public = _sidecar(dest)
    replacement = dest.with_suffix(".replacement")
    replacement.write_bytes(b'{"tags":["replacement"]}')
    rename = Path.rename

    def replace_before_claim(path, claimed):
        if path != public:
            return rename(path, claimed)
        replacement.replace(path)
        result = rename(path, claimed)
        if obstacle == "new-public-file":
            path.write_bytes(b'{"tags":["newer"]}')
        return result

    def unsupported(*args, **kwargs):
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    monkeypatch.setattr(Path, "rename", replace_before_claim)
    if obstacle != "new-public-file":
        monkeypatch.setattr(os, "link", unsupported)
    if obstacle == "rename-also-unsupported":
        monkeypatch.setattr(curator_module, "_rename_noreplace", unsupported)
    assert (await perform())["skipped"] == 0
    assert _row(api)["specified_tags"] == "land scape,winter"
    assert dest.read_bytes() == original
    claims = list(dest.parent.glob(f".frame-curator-*/{public.name}"))
    if obstacle == "hard-links-unsupported":
        assert not claims
        assert public.read_bytes() == b'{"tags":["replacement"]}'
        return
    assert len(claims) == 1
    assert claims[0].read_bytes() == b'{"tags":["replacement"]}'
    assert str(claims[0]) in caplog.text
    if obstacle == "new-public-file":
        assert public.read_bytes() == b'{"tags":["newer"]}'
    else:
        assert not public.exists()


@pytest.mark.parametrize("file_to_replace", ["image", "tag"])
async def test_inbox_move_preserves_source_replaced_at_public_name(hass, tmp_path, monkeypatch, file_to_replace):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source, dest = inbox / "art.png", library / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    replacement = inbox / "replacement"
    target = source if file_to_replace == "image" else _sidecar(source)
    replacement.write_bytes(b"replacement")
    _replace_at_removal(monkeypatch, target, replacement)

    result = await curator.async_process_inbox()
    if file_to_replace == "image":
        assert result["skipped"] == 1
        assert await api.async_get_local_art_paths() == []
        assert not source.exists() and not _sidecar(source).exists()
        [rejected] = [path for path in inbox.glob(".frame-curator-*/art.png") if path.read_bytes() == b"replacement"]
        assert not _sidecar(rejected).exists()
        [recovery] = inbox.glob(".frame-curator-recovery-*/art.png")
        assert recovery.read_bytes() == original and _sidecar(recovery).read_bytes() == TAG_BYTES
        assert not dest.exists()
    else:
        assert target.read_bytes() == b"replacement"
        assert result["count"] == 1
        assert dest.read_bytes() == original
        assert _row(api)["specified_tags"] == "land scape,winter"


async def test_inbox_keeps_tags_when_share_does_not_support_chmod(hass, tmp_path, monkeypatch):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)

    def unsupported(*args):
        raise OSError(errno.EOPNOTSUPP, "Operation not supported")

    monkeypatch.setattr(os, "fchmod", unsupported)
    assert (await curator.async_process_inbox())["count"] == 1
    assert _row(api)["specified_tags"] == "land scape,winter"
    assert (library / source.name).read_bytes() == original
    assert not _sidecar(library / source.name).exists()


async def test_inbox_keeps_tags_when_share_updates_ctime_on_close(hass, tmp_path, monkeypatch):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "art.png"
    original = _image(source)
    _sidecar(source).write_bytes(TAG_BYTES)
    open_path = Path.open

    @contextmanager
    def deferred_ctime(path, *args, **kwargs):
        with open_path(path, *args, **kwargs) as handle:
            yield handle
        if path.parent == library and args == ("xb",):
            path.chmod(path.stat().st_mode)

    monkeypatch.setattr(Path, "open", deferred_ctime)
    assert (await curator.async_process_inbox())["count"] == 1
    assert _row(api)["specified_tags"] == "land scape,winter"
    assert (library / source.name).read_bytes() == original
    assert not _sidecar(library / source.name).exists()


async def test_inbox_duplicate_search_uses_current_size_once_per_batch(hass, tmp_path, monkeypatch):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    original = library / "original.png"
    old_data = _image(original)
    await api.async_add_local_art(str(original), "", "", 4, 3, len(old_data))
    with metadata_connection(api.local_db_path, "rw") as conn:
        conn.execute("UPDATE local_art SET sha256 = ? WHERE name = ?", (
            hashlib.sha256(old_data).hexdigest(), original.name,
        ))
    Image.new("RGB", (12, 9), "blue").save(original)
    data = original.read_bytes()
    assert len(data) != len(old_data)
    (inbox / "copy.png").write_bytes(data)
    (inbox / "copy-again.png").write_bytes(data)
    other_size = library / "different-size.png"
    other_size.write_bytes(data + b"padding")
    other_digest = library / "different-digest.png"
    other_digest.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    for path in (other_size, other_digest):
        await api.async_add_local_art(str(path), "", "", 4, 3, path.stat().st_size)
    lstat = Path.lstat
    other_size_stats = []

    def observed(path, *args, **kwargs):
        if path == other_size:
            other_size_stats.append(path.name)
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", observed)
    assert (await curator.async_process_inbox())["merged_duplicates"] == 2
    assert other_size_stats == [other_size.name]
    assert set(library.iterdir()) == {original, other_size, other_digest}
    assert not list(inbox.iterdir())


async def test_inbox_merges_duplicates_registered_earlier_in_the_batch(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    data = _image(inbox / "art.png")
    copy = inbox / "copy.png"
    copy.write_bytes(data)
    _sidecar(copy).write_bytes(TAG_BYTES)

    assert (await curator.async_process_inbox())["merged_duplicates"] == 1
    assert set(library.iterdir()) == {library / "art.png"}
    assert _row(api)["specified_tags"] == "land scape,winter"


@pytest.mark.parametrize("coordinated", [
    False, pytest.param(True, marks=pytest.mark.skipif(sys.platform != "linux", reason="Linux flock coordination")),
], ids=["uncoordinated", "coordinated"])
async def test_inbox_merges_into_an_entry_with_another_spelling(hass, tmp_path, monkeypatch, coordinated):
    """On a share that ignores case, both names reach the one Library photo."""
    if coordinated:
        gate = provision_gate(tmp_path)
        _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    else:
        curator, api, inbox, library = await prepare(hass, tmp_path)
    stored, registered = library / "art.png", library / "Art.png"
    data = _image(stored)
    if registered.exists():
        pytest.skip("requires a case-sensitive filesystem to simulate case-folding lookup")
    await api.async_add_local_art(str(registered), "", "", 4, 3, len(data), specified_tags="collection")
    (inbox / "new.png").write_bytes(data)
    _sidecar(inbox / "new.png").write_bytes(b'{"tags":["winter"]}')
    mock_case_insensitive_lookup(monkeypatch, registered, stored)

    if coordinated:
        await call(hass, "process_inbox")
        assert (gate / "gate.state").read_bytes() == READY
    else:
        assert (await curator.async_process_inbox())["merged_duplicates"] == 1
    assert await api.async_get_local_art_paths() == [str(registered)]
    assert _row(api)["specified_tags"] == "collection,winter"
    assert list(library.iterdir()) == [stored] and stored.read_bytes() == data
    assert not list(inbox.iterdir())


async def test_inbox_keeps_two_photos_whose_names_differ_only_in_case(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    upper, lower = library / "Art.png", library / "art.png"
    upper_data = _image(upper, "green")
    if lower.exists():
        pytest.skip("requires a case-sensitive filesystem")
    lower_data = _image(lower, "lime")
    assert len(upper_data) == len(lower_data)
    for path in (upper, lower):
        await api.async_add_local_art(str(path), "", "", 4, 3, len(upper_data))
    (inbox / "ART.png").write_bytes(lower_data)
    _sidecar(inbox / "ART.png").write_bytes(b'{"tags":["winter"]}')

    assert (await curator.async_process_inbox())["merged_duplicates"] == 1
    with api._get_db() as conn:
        found = {row["file_path"]: row["specified_tags"] for row in conn.execute("SELECT * FROM local_art")}
    assert found == {str(upper): "", str(lower): "winter"}
    assert (upper.read_bytes(), lower.read_bytes()) == (upper_data, lower_data)


@pytest.mark.parametrize("error", [errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV])
@pytest.mark.parametrize("occupied", [False, True])
def test_restore_claim_falls_back_without_overwriting(tmp_path, monkeypatch, error, occupied):
    claim = tmp_path / "private" / "photo.jpg"
    claim.parent.mkdir()
    claim.write_bytes(b"original")
    path = tmp_path / "photo.jpg"

    def unsupported(*args, **kwargs):
        # Model a new file that appears after the hard-link attempt begins.
        if occupied:
            path.write_bytes(b"new image")
        raise OSError(error, "hard links unavailable")

    monkeypatch.setattr(os, "link", unsupported)
    assert curator_module._restore_claim(claim, path) is not occupied
    assert path.read_bytes() == (b"new image" if occupied else b"original")
    assert claim.exists() is occupied
