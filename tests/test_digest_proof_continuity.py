"""Rejected publications and revoked authority cannot revive cached proof."""

import asyncio
import threading
from pathlib import Path

import pytest
from aiohttp import ClientConnectionError
from aiohttp.web_request import Request

from custom_components.frame_curator import library_runtime, primary_share, primary_writer, share_api
from custom_components.frame_curator.primary_writer import ENROLLMENT_OPTION
from custom_components.frame_curator.share_auth import keys_to_options, new_key
from tests.test_digest_proof_cache import _advance_generation, _count_hashes, _get
from tests.test_primary_writer import ENROLLMENT_ID, _fixture_checkpoint, _generation, enrolled_fixture, enrolled_service, pytestmark

assert pytestmark and enrolled_fixture and enrolled_service


def _blank(response, status):
    assert response.status == status and "ETag" not in response.headers
    return response.read()


@pytest.mark.parametrize("final_counter", [7, 9])
async def test_rejected_second_lease_advances_or_loses_high_water(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, final_counter,
):
    storage, _, _, token = enrolled_service
    _fixture_checkpoint(storage, 8)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    assert (await _get(http, token, etag)).status == 304  # 8 -> 8

    original = share_api.ShareLibraryView._published_reply
    changed = False

    async def switch_between_leases(self, *args, **kwargs):
        nonlocal changed
        if not changed:
            changed = True
            _fixture_checkpoint(storage, final_counter)
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(share_api.ShareLibraryView, "_published_reply", switch_between_leases)
    assert await _blank(await _get(http, token, etag), 503) == b""
    _fixture_checkpoint(storage, 8)
    assert await _blank(await _get(http, token, etag), 503) == b""
    _fixture_checkpoint(storage, max(8, final_counter))
    assert await _blank(await _get(http, token, etag), 503) == b""


@pytest.mark.parametrize("lease_number", [1, 2])
async def test_lease_recheck_observes_counter_decrease(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, lease_number,
):
    storage, _, _, token = enrolled_service
    _fixture_checkpoint(storage, 8)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    original = primary_share._check
    checks = 0

    def change_during_check(*args):
        nonlocal checks
        checks += 1
        if checks == lease_number:
            _fixture_checkpoint(storage, 7)
        return original(*args)

    monkeypatch.setattr(primary_share, "_check", change_during_check)
    assert await _blank(await _get(http, token, etag), 503) == b""
    _fixture_checkpoint(storage, 8)
    assert await _blank(await _get(http, token, etag), 503) == b""


async def _set_options(hass, entry, options):
    assert hass.config_entries.async_update_entry(entry, options=options)
    await library_runtime._async_library_updated(hass, entry)


async def test_key_change_releases_warm_proofs_and_keeps_counter(
    hass, enrolled_service, hass_client_no_auth, monkeypatch,
):
    storage, entry, _, token = enrolled_service
    await _advance_generation(entry, storage)
    hashes = _count_hashes(monkeypatch)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    cache = share_api.get_share_context(hass).digest_cache
    (proof,) = cache.proofs.values()
    replacement, key = new_key("replacement fixture")
    await _set_options(hass, entry, {**entry.options, "client_keys": keys_to_options([key])})
    assert primary_writer._generation_history(hass)[ENROLLMENT_ID][0] == 8
    assert proof.file.closed and not cache.proofs
    assert await _blank(await _get(http, token, etag), 401) == b""
    assert (await _get(http, replacement, etag)).status == 304
    assert len(hashes) == 2
    storage.generation.write_bytes(_generation(7))
    assert await _blank(await _get(http, replacement, etag), 503) == b""
    storage.generation.write_bytes(_generation(8))
    again, new = new_key("second fixture")
    await _set_options(hass, entry, {**entry.options, "client_keys": keys_to_options([new])})
    assert primary_writer._generation_history(hass)[ENROLLMENT_ID] is None
    assert await _blank(await _get(http, again, etag), 503) == b""
    assert len(hashes) == 2


async def test_enrollment_revocation_disposes_cache_without_resetting_history(
    hass, enrolled_service, hass_client_no_auth, monkeypatch,
):
    storage, entry, _, token = enrolled_service
    await _advance_generation(entry, storage)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    cache = share_api.get_share_context(hass).digest_cache
    (proof,) = cache.proofs.values()
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
    options = dict(entry.options)
    del options[ENROLLMENT_OPTION]
    await _set_options(hass, entry, options)
    assert share_api.get_share_context(hass) is None
    assert proof.file.closed and not cache.proofs
    assert primary_writer._generation_history(hass)[ENROLLMENT_ID][0] == 8
    assert await _blank(await _get(http, token, etag), 404) == b""
    response = await http.get(
        "/api/frame_curator/share/image/known.png", headers={"Authorization": f"Bearer {token}"},
    )
    assert await _blank(response, 404) == b""


@pytest.mark.parametrize("phase", ["prepared_bytes", "conditional_headers", "table_headers"])
async def test_key_revocation_blocks_in_flight_reply_and_discards_proofs(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, phase,
):
    _, entry, _, token = enrolled_service
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    cache = share_api.get_share_context(hass).digest_cache
    (proof,) = cache.proofs.values()
    started = asyncio.Event()
    resume = asyncio.Event()
    resume_worker = threading.Event()
    loop = asyncio.get_running_loop()
    original_worker = share_api.prepare_library_digests
    original_hook = Request._prepare_hook

    def pause_worker(*args):
        if not resume_worker.is_set():
            loop.call_soon_threadsafe(started.set)
            assert resume_worker.wait(8) and not proof.file.closed
        return original_worker(*args)

    async def pause_hook(request, response):
        if request.path.endswith("/library") and response.status in (200, 304) and not started.is_set():
            started.set()
            await resume.wait()
        return await original_hook(request, response)

    if phase == "prepared_bytes":
        monkeypatch.setattr(share_api, "prepare_library_digests", pause_worker)
    else:
        monkeypatch.setattr(Request, "_prepare_hook", pause_hook)
    conditional = etag if phase != "table_headers" else None
    request = asyncio.create_task(_get(http, token, conditional))
    try:
        async with asyncio.timeout(5):
            await started.wait()
        replacement, key = new_key("replacement fixture")
        await _set_options(hass, entry, {**entry.options, "client_keys": keys_to_options([key])})
        assert await _blank(await _get(http, token, etag), 401) == b""
    finally:
        resume.set()
        resume_worker.set()
    response = await request
    assert await _blank(response, 503) == b""
    assert proof.file.closed and not cache.proofs
    assert (await _get(http, replacement, etag)).status == 304


@pytest.mark.parametrize("route,conditional", [
    ("image", True), ("image", False), ("thumb", True), ("thumb", False),
])
async def test_revocation_before_file_headers_sends_no_digest_or_bytes(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, route, conditional,
):
    _, entry, _, token = enrolled_service
    Path(entry.runtime_data.primary.thumbs_dir).mkdir(mode=0o700)
    http = await hass_client_no_auth()
    url = f"/api/frame_curator/share/{route}/known.png"
    headers = {"Authorization": f"Bearer {token}"}
    response = await http.get(url, headers=headers)
    assert response.status == 200
    etag = response.headers["ETag"]
    assert await response.read()
    if conditional:
        headers["If-None-Match"] = etag
    entered = asyncio.Event()
    resume = asyncio.Event()
    hook = Request._prepare_hook

    async def pause(request, response):
        if request.path == url and response.status in (200, 304) and not entered.is_set():
            entered.set()
            await resume.wait()
        return await hook(request, response)

    monkeypatch.setattr(Request, "_prepare_hook", pause)
    request = asyncio.create_task(http.get(url, headers=headers))
    try:
        async with asyncio.timeout(5):
            await entered.wait()
        await _set_options(hass, entry, {**entry.options, "client_keys": []})
    finally:
        resume.set()
    try:
        response = await request
    except ClientConnectionError:
        assert route == "image" and not conditional
    else:
        assert response.status in (401, 503)
        assert "ETag" not in response.headers and await response.read() == b""
