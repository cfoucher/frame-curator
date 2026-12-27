"""Real enrolled entry points with synthetic media, provider replies and locks."""

import asyncio
import hashlib
import io
import os
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from PIL import Image

from custom_components.frame_curator import crop, curator, library_db, library_runtime, primary_metadata, thumbs
from custom_components.frame_curator.const import CONF_AI_PROVIDER, CONF_FOCUS_BACKFILL, DOMAIN
from custom_components.frame_curator.curator import ContentCurator
from custom_components.frame_curator.library_guard import curator_lock
from custom_components.frame_curator.thumbs import async_backfill
from tests.test_primary_writer import (
    HOLD,
    READY,
    _available_elsewhere,
    _generation,
    _held_elsewhere,
    _load_enrolled,
    enrolled_fixture,
    enrolled_service,
    pytestmark,
)
from tests.test_tag_files import mock_case_insensitive_lookup

assert pytestmark and enrolled_fixture and enrolled_service
BOX = {"v": 1, "source": "ai", "box": [0.1, 0.2, 0.8, 0.9]}


def _edit(storage, sql, args=()):
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(sql, args)


def _row(storage, columns, name="art.png"):
    with closing(sqlite3.connect(storage.db)) as conn:
        return conn.execute(f"SELECT {columns} FROM local_art WHERE name = ?", (name,)).fetchone()


def _assert_off_gate(hass, storage):
    assert not curator_lock(hass).locked()
    assert _available_elsewhere(storage.lock)


async def _tag_service(hass):
    await hass.services.async_call(DOMAIN, "tag_untagged", {}, blocking=True)


async def test_enrolled_tag_edit_obeys_admission_but_read_leaves_generation_alone(hass, enrolled_service):
    from homeassistant.exceptions import ServiceValidationError

    storage, _, _, _ = enrolled_service
    _edit(storage, "UPDATE local_art SET tags='forest', ai_tags='forest' WHERE name='art.png'")
    original = _row(storage, "revision")

    async def update(**data):
        return await hass.services.async_call(
            DOMAIN, "update_tags", {"name": "art.png", **data}, blocking=True, return_response=True,
        )

    with _held_elsewhere(storage.lock, "shared"):
        snapshot = await update()
        assert snapshot["ai_tags"] == ["forest"]
        with pytest.raises(ServiceValidationError):
            await update(add=["collection"])
    assert _row(storage, "revision") == original
    assert storage.generation.read_bytes() == _generation(7)
    result = await update(add=["collection"])
    assert result["tags"] == ["collection", "forest"]
    assert _row(storage, "specified_tags, ai_tags") == ("collection", "forest")
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY


async def test_tag_edit_upgrades_older_enrolled_database_only_when_admitted(hass, enrolled_fixture):
    storage, _, _, _ = enrolled_fixture
    _edit(storage, "ALTER TABLE local_art DROP COLUMN suppressed_tags")
    _edit(storage, "UPDATE local_art SET tags='forest', ai_tags='forest' WHERE name='art.png'")
    await _load_enrolled(hass, enrolled_fixture)

    result = await hass.services.async_call(
        DOMAIN, "update_tags", {"name": "art.png", "remove": ["forest"]}, blocking=True, return_response=True,
    )
    assert result["tags"] == []
    assert _row(storage, "tags, ai_tags, suppressed_tags") == ("", "forest", "forest")
    assert storage.state.read_bytes() == READY


async def test_enrolled_tag_edit_does_not_mutate_a_replacement_photo(hass, enrolled_service, monkeypatch):
    from homeassistant.exceptions import ServiceValidationError

    storage, entry, image, _ = enrolled_service
    _edit(storage, "UPDATE local_art SET tags='winter', specified_tags='winter' WHERE name='art.png'")
    writer = entry.runtime_data.primary.writer
    commit = writer.async_commit

    async def replace_then_commit(*args, **kwargs):
        Image.new("RGB", (8, 11), "green").save(image)
        with closing(sqlite3.connect(storage.db)) as conn, conn:
            conn.execute("DELETE FROM local_art WHERE name='art.png'")
            conn.execute("INSERT INTO local_art (file_path,tags,specified_tags) VALUES (?, 'winter', 'winter')", (str(image),))
        return await commit(*args, **kwargs)

    monkeypatch.setattr(writer, "async_commit", replace_then_commit)
    with pytest.raises(ServiceValidationError, match="changed"):
        await hass.services.async_call(
            DOMAIN, "update_tags", {"name": "art.png", "remove": ["winter"]}, blocking=True, return_response=True,
        )
    assert _row(storage, "tags, specified_tags") == ("winter", "winter")
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("replace_original", [False, True])
async def test_enrolled_inbox_merges_a_duplicate_without_creating_a_row(hass, enrolled_service, monkeypatch, replace_original):
    storage, entry, image, _ = enrolled_service
    if replace_original:
        old_bytes = image.read_bytes()
        _edit(storage, "UPDATE local_art SET file_size=?, sha256=? WHERE name='art.png'", (
            len(old_bytes), hashlib.sha256(old_bytes).hexdigest(),
        ))
        Image.new("RGB", (24, 15), "green").save(image)
        assert image.stat().st_size != len(old_bytes)
    duplicate = storage.inbox / "duplicate.png"
    tag_file = storage.inbox / "duplicate.png.tags.json"
    duplicate.write_bytes(image.read_bytes())
    tag_file.write_text('{"tags":["collection"]}')
    monkeypatch.setattr(ContentCurator, "_build_analyzer", lambda _: (None, "", None))

    result = await ContentCurator(hass, entry, None).async_process_inbox()
    assert (result["count"], result["merged_duplicates"], result["skipped"]) == (1, 1, 0)
    assert not duplicate.exists()
    assert not tag_file.exists()
    assert _row(storage, "tags, specified_tags") == ("collection", "collection")
    assert _row(storage, "name", name="duplicate.png") is None
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY


async def test_enrolled_inbox_merges_into_an_entry_with_another_spelling(hass, enrolled_service, monkeypatch):
    storage, entry, image, _ = enrolled_service
    registered = image.with_name("Art.png")
    _edit(storage, "UPDATE local_art SET name=?, file_path=? WHERE name='art.png'", (registered.name, str(registered)))
    duplicate = storage.inbox / "duplicate.png"
    duplicate.write_bytes(image.read_bytes())
    duplicate.with_name("duplicate.png.tags.json").write_text('{"tags":["collection"]}')
    before = sorted(storage.library.iterdir())
    mock_case_insensitive_lookup(monkeypatch, registered, image)
    monkeypatch.setattr(ContentCurator, "_build_analyzer", lambda _: (None, "", None))

    result = await ContentCurator(hass, entry, None).async_process_inbox()
    assert (result["count"], result.get("merged_duplicates"), result["skipped"]) == (1, 1, 0)
    assert not duplicate.exists()
    assert sorted(storage.library.iterdir()) == before
    assert _row(storage, "specified_tags", name="Art.png") == ("collection",)
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize(("statuses", "imported", "stopped"), [
    ([400, 200, 400, 200, 400], {"1.png", "3.png"}, False),
    ([400, 400, 400, 200], set(), True),
])
async def test_enrolled_inbox_counts_consecutive_provider_failures(
    hass, enrolled_service, monkeypatch, statuses, imported, stopped,
):
    storage, entry, _, _ = enrolled_service
    names = [f"{number}.png" for number in range(len(statuses))]
    for number, name in enumerate(names):
        Image.new("RGB", (4, 3), (number * 40, 0, 0)).save(storage.inbox / name)
    replies = iter(statuses)
    attempts = []

    async def analyze(*args, **kwargs):
        status = next(replies)
        attempts.append(status)
        if status == 200:
            return {"tags": ["art"], "description": "Artwork"}
        return {"error": "AI provider request failed (HTTP 400)", "status": 400, "category": "configuration"}

    analyzer = SimpleNamespace(analyze_image=analyze)
    monkeypatch.setattr(ContentCurator, "_build_analyzer", lambda _: (analyzer, "key", None))

    result = await ContentCurator(hass, entry, None).async_process_inbox()

    assert attempts == (statuses[:3] if stopped else statuses)
    assert ("error" in result) is stopped
    assert result["count"] == len(imported)
    assert {name for name in names if (storage.library / name).exists()} == imported
    assert {name for name in names if (storage.inbox / name).exists()} == set(names) - imported


@pytest.mark.parametrize("change", [None, "image", "row", "busy"])
async def test_enrolled_tag_service_preserves_existing_metadata(hass, enrolled_service, monkeypatch, change):
    storage, _, image, _ = enrolled_service
    manual = crop.manual_focus(None, whole=True, at="fixture")
    _edit(storage, "UPDATE local_art SET ai_tagged_at = 'known' WHERE name = 'known.png'")
    _edit(storage, "UPDATE local_art SET specified_tags='Gallery', tags='Gallery', description='same', focus=? "
          "WHERE name='art.png'", (crop.dump_focus(manual),))
    before = _row(storage, "tags, specified_tags, ai_tags, ai_tagged_at, focus, revision")
    calls = []

    class Analyzer:
        async def analyze_image(self, data, **kwargs):
            _assert_off_gate(hass, storage)
            with Image.open(io.BytesIO(data)) as payload:
                assert payload.format == "JPEG"
                assert payload.size == (8, 11)
            calls.append(data)
            if change == "image":
                Image.new("RGB", (8, 11), "green").save(image)
            elif change == "row":
                _edit(storage, "UPDATE local_art SET legacy_playlist_marker=1 WHERE name='art.png'")
            return {"tags": ["Gallery"], "description": "same", "focus": BOX}

    monkeypatch.setattr(ContentCurator, "_build_analyzer", lambda _: (Analyzer(), "fixture", None))
    if change is None:
        write = library_db.tag_local_art

        def observe(*args, **kwargs):
            assert storage.state.read_bytes() == HOLD
            assert storage.generation.read_bytes() == _generation(8)
            assert not _available_elsewhere(storage.lock, "shared")
            return write(*args, **kwargs)

        monkeypatch.setattr(library_db, "tag_local_art", observe)
    if change == "busy":
        writer = enrolled_service[1].runtime_data.primary.writer
        commit = writer.async_commit

        async def busy(*args):
            with _held_elsewhere(storage.lock, "shared"):
                return await commit(*args)

        monkeypatch.setattr(writer, "async_commit", busy)
    await _tag_service(hass)
    assert len(calls) == 1
    after = _row(storage, "tags, specified_tags, ai_tags, ai_tagged_at, focus, revision")
    if change is None:
        assert after[:3] == ("Gallery", "Gallery", "Gallery")
        assert after[3]
        assert after[4:] == before[4:]
    else:
        assert after == before
    assert storage.generation.read_bytes() == _generation(7 if change == "busy" else 8)
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("answer", ["box", "marker", "manual", "replacement", "model"])
async def test_enrolled_focus_worker_rechecks_ai_input(hass, enrolled_service, monkeypatch, answer):
    storage, entry, image, _ = enrolled_service
    sleeps = []

    class Analyzer:
        supports_focus = True
        model_name = "fixture"

        async def analyze_focus(self, data, **kwargs):
            _assert_off_gate(hass, storage)
            if answer == "manual":
                await hass.services.async_call(
                    DOMAIN, "set_crop", {"name": "art.png", "action": "whole"},
                    blocking=True, return_response=True,
                )
            if answer == "replacement" and len(sleeps) == 2:
                Image.new("RGB", (8, 11), "green").save(image)
            if answer == "model":
                monkeypatch.setattr(entry.runtime_data.focus, "_settings", lambda: "changed")
            return {"focus": BOX} if answer in ("box", "manual", "model") else {}

    async def sleep(delay):
        _assert_off_gate(hass, storage)
        sleeps.append(delay)

    focus = entry.runtime_data.focus
    assert focus is not None
    monkeypatch.setattr(focus, "_analyzer_factory", lambda: (Analyzer(), "fixture", None))
    monkeypatch.setattr(focus, "_sleep", sleep)
    for _ in range(3 if answer in ("marker", "replacement") else 1):
        await focus._pass()
    raw, = _row(storage, "focus")
    actual = crop.parse_focus(raw)
    if answer == "manual":
        assert actual["source"] == "manual"
    elif answer == "box":
        assert actual["box"] == BOX["box"]
    elif answer == "marker":
        assert actual["model"] == "fixture" and actual["none"]
    else:
        assert actual is None
    expected = {"box": 8, "marker": 8, "manual": 9, "replacement": 8, "model": 7}
    assert storage.generation.read_bytes() == _generation(expected[answer])
    assert storage.state.read_bytes() == READY


async def test_enrolled_share_hash_and_thumb_are_reused_by_backfill(hass, enrolled_service, hass_client_no_auth):
    storage, entry, image, token = enrolled_service
    primary = entry.runtime_data.primary
    Path(primary.thumbs_dir).mkdir(mode=0o700)
    http = await hass_client_no_auth()
    headers = {"Authorization": f"Bearer {token}"}
    path = "/api/frame_curator/share"
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    response = await http.get(f"{path}/image/art.png", headers=headers)
    assert response.status == 200
    assert await response.read() == image.read_bytes()
    assert response.headers["ETag"] == f'"{digest}"'
    assert _row(storage, "sha256") == (digest,)
    assert storage.generation.read_bytes() == _generation(8)
    response = await http.get(f"{path}/thumb/art.png", headers=headers)
    assert response.status == 200
    assert response.headers["ETag"] == f'"{digest}-t1"'
    with Image.open(io.BytesIO(await response.read())) as thumb:
        assert thumb.format == "JPEG"
        assert thumb.size == (8, 11)
    assert storage.generation.read_bytes() == _generation(9)
    await async_backfill(hass, primary)
    assert storage.generation.read_bytes() == _generation(10)  # Only known.png
    with _held_elsewhere(storage.lock):
        response = await http.get(f"{path}/thumb/known.png", headers=headers)
        assert response.status == 503
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("change", ["file", "row", "path", "runtime"])
async def test_enrolled_share_discards_stale_digest(hass, enrolled_service, hass_client_no_auth, monkeypatch, change):
    storage, entry, image, token = enrolled_service
    writer = entry.runtime_data.primary.writer
    commit = writer.async_commit

    async def intervening_change(*args):
        if change == "file":
            Image.new("RGB", (8, 11), "green").save(image)
        elif change == "row":
            _edit(storage, "UPDATE local_art SET legacy_playlist_marker=1 WHERE name='art.png'")
        elif change == "path":
            _edit(storage, "UPDATE local_art SET file_path='/unregistered/art.png' WHERE name='art.png'")
        else:
            entry.runtime_data.retiring = True
        return await commit(*args)

    monkeypatch.setattr(writer, "async_commit", intervening_change)
    http = await hass_client_no_auth()
    response = await http.get("/api/frame_curator/share/image/art.png", headers={"Authorization": f"Bearer {token}"})
    assert response.status == {"path": 404, "runtime": 503}.get(change, 200)
    assert "ETag" not in response.headers
    assert _row(storage, "sha256") == (None,)
    assert storage.generation.read_bytes() == _generation(7 if change == "runtime" else 8)
    assert storage.state.read_bytes() == READY


async def test_thumbnail_directory_cannot_alias_library(hass, enrolled_service, hass_client_no_auth, monkeypatch):
    storage, entry, image, token = enrolled_service
    Path(entry.runtime_data.primary.thumbs_dir).symlink_to(storage.library, target_is_directory=True)
    monkeypatch.setattr(thumbs, "_prepare_thumb", lambda *_: pytest.fail("Rendered into an unsafe cache"))
    before = image.read_bytes()
    http = await hass_client_no_auth()
    response = await http.get("/api/frame_curator/share/thumb/art.png", headers={"Authorization": f"Bearer {token}"})
    assert response.status == 503
    assert image.read_bytes() == before
    assert storage.generation.read_bytes() == _generation(7)


@pytest.mark.parametrize("change", ["cache_directory", "source"])
async def test_enrolled_thumb_discards_stale_render(hass, enrolled_service, hass_client_no_auth, monkeypatch, change):
    storage, entry, image, token = enrolled_service
    primary = entry.runtime_data.primary
    directory = Path(primary.thumbs_dir)
    directory.mkdir(mode=0o700)
    commit = primary.writer.async_commit

    async def intervening_change(*args):
        _assert_off_gate(hass, storage)
        if change == "cache_directory":
            directory.rename(directory.with_name("old-thumbs"))
            directory.mkdir(mode=0o700)
        else:
            Image.new("RGB", (8, 11), "green").save(image)
        return await commit(*args)

    monkeypatch.setattr(primary.writer, "async_commit", intervening_change)
    http = await hass_client_no_auth()
    response = await http.get("/api/frame_curator/share/thumb/art.png", headers={"Authorization": f"Bearer {token}"})
    assert response.status == 503
    assert list(directory.iterdir()) == []
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY


async def test_enrolled_share_does_not_queue_optional_digest(hass, enrolled_service, hass_client_no_auth):
    storage, _, image, token = enrolled_service
    http = await hass_client_no_auth()
    async with curator_lock(hass), asyncio.timeout(2):
        response = await http.get(
            "/api/frame_curator/share/image/art.png", headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status == 200
        assert "ETag" not in response.headers
        assert await response.read() == image.read_bytes()
    assert _row(storage, "sha256") == (None,)
    assert storage.generation.read_bytes() == _generation(7)


async def test_enrolled_share_suppresses_digest_after_failed_publication(
    hass, enrolled_service, hass_client_no_auth, monkeypatch,
):
    storage, entry, image, token = enrolled_service

    def fail_ready(*_):
        raise OSError("fixture could not finish the durable publication")

    monkeypatch.setattr(entry.runtime_data.primary.writer.storage, "_finish", fail_ready)
    http = await hass_client_no_auth()
    for _ in range(2):
        response = await http.get(
            "/api/frame_curator/share/image/art.png", headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status == 200
        assert "ETag" not in response.headers
        assert await response.read() == image.read_bytes()
    assert _row(storage, "sha256") == (hashlib.sha256(image.read_bytes()).hexdigest(),)
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == HOLD


@pytest.mark.parametrize("state", ["ready_before_sync", "hold", "invalid_generation", "curator_busy"])
async def test_all_enrolled_share_routes_require_publication(
    hass, enrolled_service, hass_client_no_auth, state,
):
    storage, entry, _, token = enrolled_service
    primary = entry.runtime_data.primary
    Path(primary.thumbs_dir).mkdir(mode=0o700)
    known = storage.library / "known.png"
    await thumbs.async_index_new_file(hass, str(known))
    http = await hass_client_no_auth()
    headers = {"Authorization": f"Bearer {token}"}
    prefix = "/api/frame_curator/share"
    replies = {
        "library": ((await http.get(f"{prefix}/library", headers=headers)).headers["ETag"], 503),
        "image/known.png": (f'"{hashlib.sha256(known.read_bytes()).hexdigest()}"', 200),
        "thumb/known.png": (f'"{hashlib.sha256(known.read_bytes()).hexdigest()}-t1"', 503),
    }

    async def check():
        for route, (etag, status) in replies.items():
            response = await http.get(f"{prefix}/{route}", headers={**headers, "If-None-Match": etag})
            assert response.status == status, route
            assert "ETag" not in response.headers
            assert await response.read() == (known.read_bytes() if route.startswith("image/") else b"")

    if state == "ready_before_sync":
        with _held_elsewhere(storage.lock):
            assert storage.state.read_bytes() == READY
            await check()
    elif state == "curator_busy":
        async with curator_lock(hass), asyncio.timeout(3):
            await check()
        assert _available_elsewhere(storage.lock)
    else:
        if state == "hold":
            storage.state.write_bytes(HOLD)
        else:
            storage.generation.write_bytes(b"invalid")
        # No conditional request: the old /library route would disclose sha256 in its JSON.
        response = await http.get(f"{prefix}/library", headers=headers)
        assert response.status == 503
        assert await response.read() == b""
        await check()


async def test_share_refuses_visible_ready_before_directory_sync(
    hass, enrolled_service, hass_client_no_auth, monkeypatch,
):
    storage, entry, _, token = enrolled_service
    primary = entry.runtime_data.primary
    Path(primary.thumbs_dir).mkdir(mode=0o700)
    known = storage.library / "known.png"
    await thumbs.async_index_new_file(hass, str(known))
    digest = hashlib.sha256(known.read_bytes()).hexdigest()
    http = await hass_client_no_auth()
    headers = {"Authorization": f"Bearer {token}"}
    prefix = "/api/frame_curator/share"
    published_ready = threading.Event()
    finish = threading.Event()
    actual_fsync = os.fsync

    def pause_before_sync(fd):
        if os.path.samestat(os.fstat(fd), storage.gate.stat()) and storage.state.read_bytes() == READY:
            published_ready.set()
            assert finish.wait(10)
        return actual_fsync(fd)

    monkeypatch.setattr(os, "fsync", pause_before_sync)
    crop_call = hass.async_create_task(hass.services.async_call(
        DOMAIN, "set_crop", {"name": "art.png", "action": "whole"}, blocking=True, return_response=True,
    ))
    try:
        assert await asyncio.to_thread(published_ready.wait, 5)
        for route, status in [("library", 503), ("image/known.png", 200), ("thumb/known.png", 503)]:
            response = await http.get(
                f"{prefix}/{route}", headers={**headers, "If-None-Match": "*"},
            )
            assert response.status == status
            assert "ETag" not in response.headers
    finally:
        finish.set()
        await crop_call

    conditional = []
    actual_prepare = web.Response.prepare

    async def observe_prepare(response, request):
        if response.status == 304 and not response.prepared:
            assert curator_lock(hass).locked()
            assert not _available_elsewhere(storage.lock)
            assert _available_elsewhere(storage.lock, "shared")
            conditional.append(request.path)
        return await actual_prepare(response, request)

    monkeypatch.setattr(web.Response, "prepare", observe_prepare)
    response = await http.get(f"{prefix}/library", headers=headers)
    table_etag = response.headers["ETag"]
    assert any(row["sha256"] == digest for row in (await response.json())["rows"])
    routes = {"library": table_etag, "image/known.png": f'"{digest}"', "thumb/known.png": f'"{digest}-t1"'}
    for route, etag in routes.items():
        response = await http.get(f"{prefix}/{route}", headers={**headers, "If-None-Match": etag})
        assert response.status == 304
        assert response.headers["ETag"] == etag
    assert conditional == [f"{prefix}/{route}" for route in routes]
    assert _available_elsewhere(storage.lock)


@pytest.mark.parametrize("variant", ["image", "thumb"])
async def test_enrolled_share_rejects_file_swap_between_db_and_file_checks(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, variant,
):
    storage, entry, _, token = enrolled_service
    primary = entry.runtime_data.primary
    Path(primary.thumbs_dir).mkdir(mode=0o700)
    known = storage.library / "known.png"
    await thumbs.async_index_new_file(hass, str(known))
    digest = hashlib.sha256(known.read_bytes()).hexdigest()
    old_etag = f'"{digest if variant == "image" else digest + "-t1"}"'
    old_row = primary_metadata._row
    changed = False

    def swap(conn, name):
        nonlocal changed
        result = old_row(conn, name)
        if not changed and name == "known.png":
            changed = True
            replacement = known.with_suffix(".replacement")
            Image.new("RGB", (8, 11), "black").save(replacement, "PNG")
            replacement.replace(known)
        return result

    monkeypatch.setattr(primary_metadata, "_row", swap)
    http = await hass_client_no_auth()
    response = await http.get(
        f"/api/frame_curator/share/{variant}/known.png",
        headers={"Authorization": f"Bearer {token}", "If-None-Match": old_etag},
    )
    assert changed
    assert response.status == (200 if variant == "image" else 503)
    assert "ETag" not in response.headers
    if variant == "image":
        assert await response.read() == known.read_bytes()


@pytest.mark.parametrize("route", ["image", "thumb", "library"])
async def test_repeated_enrolled_conditionals_require_current_bytes(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, route,
):
    storage, entry, image, token = enrolled_service
    Path(entry.runtime_data.primary.thumbs_dir).mkdir(mode=0o700)
    known = storage.library / "known.png"
    replacement = known.with_suffix(".replacement")
    Image.new("RGB", (8, 11), "red").save(known, "PNG", compress_level=0)
    Image.new("RGB", (8, 11), "blue").save(replacement, "PNG", compress_level=0)
    original_bytes, replacement_bytes = known.read_bytes(), replacement.read_bytes()
    assert len(original_bytes) == len(replacement_bytes) and original_bytes != replacement_bytes
    old_inode = known.stat().st_ino
    old_digest = hashlib.sha256(original_bytes).hexdigest()
    _edit(storage, "UPDATE local_art SET sha256=? WHERE name='known.png'", (old_digest,))
    http = await hass_client_no_auth()
    auth = {"Authorization": f"Bearer {token}"}
    prefix = "/api/frame_curator/share"
    good_digest = hashlib.sha256(image.read_bytes()).hexdigest()
    assert (await http.get(f"{prefix}/image/art.png", headers=auth)).headers["ETag"] == f'"{good_digest}"'
    table = await http.get(f"{prefix}/library", headers=auth)
    table_body = await table.json()
    table_etag = table.headers["ETag"]
    original_row = primary_metadata._row

    def replace_on_row_read(conn, name):
        row = original_row(conn, name)
        if name == known.name and replacement.exists():
            replacement.replace(known)
        return row

    monkeypatch.setattr(primary_metadata, "_row", replace_on_row_read)
    response = await http.get(f"{prefix}/image/known.png", headers={**auth, "If-None-Match": f'"{old_digest}"'})
    assert response.status == 200
    assert "ETag" not in response.headers
    assert await response.read() == replacement_bytes
    assert known.stat().st_ino != old_inode
    assert _row(storage, "sha256", "known.png") == (old_digest,)

    endpoints = {
        "image": ("image/known.png", f'"{old_digest}"'),
        "thumb": ("thumb/known.png", f'"{old_digest}-t1"'),
        "library": (f"library?epoch={table_body['epoch']}&since={table_body['revision']}", table_etag),
    }
    endpoint, etag = endpoints[route]
    headers = {**auth, "If-None-Match": etag}
    for _ in range(2):
        response = await http.get(f"{prefix}/{endpoint}", headers=headers)
        assert response.status == 200
        assert "ETag" not in response.headers
        if route == "image":
            assert await response.read() == replacement_bytes
        elif route == "thumb":
            with Image.open(io.BytesIO(await response.read())) as thumbnail:
                red, _, blue = thumbnail.getpixel((0, 0))
                assert blue > red
        else:
            body = await response.json()
            assert body["full"] is True
            rows = {row["name"]: row["sha256"] for row in body["rows"]}
            assert rows == {"art.png": good_digest, "known.png": None}

    # A new inode with the original bytes can use the original digest again.
    replacement.write_bytes(original_bytes)
    replacement.replace(known)
    if route == "library":
        # The actual Share client clears its prior ETag after the redacted
        # response, but still sends the unchanged epoch and revision.
        recovered = await http.get(f"{prefix}/{endpoint}", headers=auth)
        recovered_body = await recovered.json()
        assert recovered_body["full"] is True
        assert {row["name"]: row["sha256"] for row in recovered_body["rows"]} == {
            "art.png": good_digest, "known.png": old_digest,
        }
    response = await http.get(f"{prefix}/{endpoint}", headers=headers)
    assert response.status == 304
    assert response.headers["ETag"] == etag


@pytest.mark.parametrize("worker,change", [
    ("tag", "settings"), ("tag", "runtime"), ("focus", "settings"), ("focus", "runtime"),
])
async def test_enrolled_ai_does_not_send_after_settings_or_runtime_changes_during_read(
    hass, enrolled_service, monkeypatch, worker, change,
):
    storage, entry, _, _ = enrolled_service
    runtime = entry.runtime_data
    calls = []
    real_read = curator._read_library_image
    real_executor = hass.async_add_executor_job

    def executor(function, *args):
        submitted = real_executor(function, *args)
        if function is not real_read:
            return submitted

        async def change_after_read():
            result = await submitted
            if change == "runtime":
                runtime.retiring = True
            else:
                assert hass.config_entries.async_update_entry(entry, options={
                    **entry.options,
                    CONF_AI_PROVIDER: "none",
                    CONF_FOCUS_BACKFILL: False,
                })
            return result

        return hass.async_create_task(change_after_read())

    class Analyzer:
        supports_focus = True
        model_name = "fixture"

        async def analyze_image(self, *_args, **_kwargs):
            calls.append("tag")
            return {"tags": ["fixture"]}

        async def analyze_focus(self, *_args, **_kwargs):
            calls.append("focus")
            return {"focus": BOX}

    async def sleep(_delay):
        pass

    # Suppress the separate option listener: exercise the in-flight method's check.
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
    monkeypatch.setattr(hass, "async_add_executor_job", executor)
    monkeypatch.setattr(ContentCurator, "_build_analyzer", lambda _: (Analyzer(), "fixture", None))
    monkeypatch.setattr(runtime.focus, "_sleep", sleep)
    _edit(storage, "UPDATE local_art SET ai_tagged_at='known' WHERE name='known.png'")
    if worker == "tag":
        await _tag_service(hass)
    else:
        await runtime.focus._pass()
    assert calls == []
    assert _row(storage, "ai_tagged_at, focus") == (None, None)
    assert storage.generation.read_bytes() == _generation(7)


@pytest.mark.parametrize("condition", ["success", "busy", "stale"])
async def test_enrolled_new_file_index_observes_guarded_media(
    hass, enrolled_service, monkeypatch, condition,
):
    storage, entry, image, _ = enrolled_service
    primary = entry.runtime_data.primary
    directory = Path(primary.thumbs_dir)
    directory.mkdir(mode=0o700)
    if condition == "stale":
        commit = primary.writer.async_commit
        changed = False

        async def replace_before_commit(*args):
            nonlocal changed
            if not changed:
                Image.new("RGB", (8, 11), "green").save(image)
                changed = True
            return await commit(*args)

        monkeypatch.setattr(primary.writer, "async_commit", replace_before_commit)
    if condition == "busy":
        with _held_elsewhere(storage.lock, "shared"):
            await thumbs.async_index_new_file(hass, str(image))
    else:
        await thumbs.async_index_new_file(hass, str(image))
    if condition == "success":
        assert _row(storage, "sha256") == (hashlib.sha256(image.read_bytes()).hexdigest(),)
        (thumbnail,) = directory.iterdir()
        with Image.open(thumbnail) as stored:
            assert stored.format == "JPEG"
    else:
        assert _row(storage, "sha256") == (None,)
        assert list(directory.iterdir()) == []
    assert storage.generation.read_bytes() == _generation({"success": 9, "busy": 7, "stale": 8}[condition])
    assert storage.state.read_bytes() == READY


async def test_enrolled_start_registers_only_metadata_tasks(hass, enrolled_fixture, monkeypatch):
    storage, entry, _, _ = enrolled_fixture
    on_started = []
    monkeypatch.setattr(library_runtime, "async_at_started", lambda _, callback: on_started.append(callback) or (lambda: None))
    monkeypatch.setattr(ContentCurator, "_build_analyzer", lambda _: (None, "", "fixture offline"))
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert len(on_started) == 1
    Path(entry.runtime_data.primary.thumbs_dir).mkdir(mode=0o700)
    await on_started[0](hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not storage.replica.exists()
    assert storage.part.read_bytes() == b"unfinished"
    assert _row(storage, "sha256")[0]
    assert entry.runtime_data.focus.status.state == "disabled"
