"""Behavior of the disposable Share digest cache."""

import hashlib
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from custom_components.frame_curator import primary_writer, share_api, share_digest_cache, thumbs
from custom_components.frame_curator.const import DOMAIN
from tests.test_primary_recovery import recovery as recovery
from tests.test_primary_writer import (
    ENROLLMENT_ID,
    HOLD,
    READY,
    _generation,
    enrolled_fixture,
    enrolled_service,
    pytestmark,
)

assert pytestmark and enrolled_fixture and enrolled_service
LIBRARY_URL = "/api/frame_curator/share/library"


async def test_digest_cache_close_attempts_every_descriptor(tmp_path):
    cache = share_digest_cache.LibraryDigestCache()
    cache.publication = object()
    first_error = OSError("injected first proof close error")
    second_error = OSError("injected second proof close error")

    class ProofFile:
        def __init__(self, name, error):
            self.file = (tmp_path / name).open("w+b")
            self.error = error

        def close(self):
            self.file.close()
            if self.error:
                raise self.error

    files = [
        ProofFile("last", None), ProofFile("middle", second_error), ProofFile("first", first_error),
    ]
    try:
        cache.proofs.update((str(index), share_digest_cache.DigestProof((), file)) for index, file in enumerate(files))
        with pytest.raises(OSError) as caught:
            await cache.async_close()
        assert caught.value is first_error
        assert all(file.file.closed for file in files)
        assert cache.closed and not cache.proofs and cache.publication is None
        assert any(str(second_error) in note for note in caught.value.__notes__)
    finally:
        for file in files:
            file.file.close()


def _count_hashes(monkeypatch):
    real = thumbs._file_sha256
    calls = []

    def count(file):
        calls.append(Path(file.name).name if isinstance(file.name, str) else file.fileno())
        return real(file)

    monkeypatch.setattr(thumbs, "_file_sha256", count)
    return calls


async def _get(http, token, etag=None):
    headers = {"Authorization": f"Bearer {token}"}
    if etag is not None:
        headers["If-None-Match"] = etag
    return await http.get(LIBRARY_URL, headers=headers)


async def _advance_generation(entry, storage):
    def write():
        with closing(sqlite3.connect(storage.db)) as conn, conn:
            conn.execute("UPDATE local_art SET legacy_playlist_marker = 1 WHERE name = 'known.png'")

    async def work(scope):
        await scope.async_run_job(write)

    async def verify(_scope):
        return True

    await entry.runtime_data.primary.writer.async_commit(work, verify)


async def test_reuses_verified_digest_until_revision_neutral_generation_advances(
    hass, enrolled_service, hass_client_no_auth, monkeypatch,
):
    storage, entry, _, token = enrolled_service
    hashes = _count_hashes(monkeypatch)
    http = await hass_client_no_auth()
    response = await _get(http, token)
    assert response.status == 200
    etag = response.headers["ETag"]
    assert len(hashes) == 1
    response = await _get(http, token, etag)
    assert response.status == 304
    assert len(hashes) == 1

    await _advance_generation(entry, storage)
    assert storage.generation.read_bytes() == _generation(8)
    response = await _get(http, token, etag)
    assert response.status == 304  # The epoch and library revision did not change.
    assert len(hashes) == 2
    assert (await _get(http, token, etag)).status == 304
    assert len(hashes) == 2


@pytest.mark.parametrize("fault", ["hold", "malformed", "reload", "epoch"])
async def test_missing_trust_clears_cached_digest(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, fault,
):
    storage, entry, _, token = enrolled_service
    hashes = _count_hashes(monkeypatch)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    assert (await _get(http, token, etag)).status == 304
    if fault == "reload":
        assert await hass.config_entries.async_reload(entry.entry_id)
    elif fault == "epoch":
        with closing(sqlite3.connect(storage.db)) as conn, conn:
            conn.execute("UPDATE library_meta SET value = 'other-epoch' WHERE key = 'epoch'")
    else:
        if fault == "hold":
            storage.state.write_bytes(HOLD)
        else:
            storage.generation.write_bytes(b"unknown")
        denied = await _get(http, token, etag)
        assert denied.status == 503 and "ETag" not in denied.headers
        assert len(hashes) == 1
        storage.state.write_bytes(READY)
        storage.generation.write_bytes(_generation(7))
    result = await _get(http, token, etag)
    if fault in ("hold", "malformed"):
        # The combined writer pins the record identity as well as its
        # counter. Rewriting the same value cannot regain proven continuity.
        assert result.status == 503 and "ETag" not in result.headers
        assert primary_writer._generation_history(hass)[ENROLLMENT_ID] is None
        assert len(hashes) == 1
    else:
        assert result.status == (200 if fault == "epoch" else 304)
        assert len(hashes) == 2


@pytest.mark.parametrize("replace", [True, False])
async def test_changed_same_size_file_never_reuses_cached_bytes(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, replace,
):
    storage, _, _, token = enrolled_service
    original = storage.library / "known.png"
    replacement = original.with_suffix(".next")
    Image.new("RGB", (8, 11), "red").save(original, "PNG", compress_level=0)
    Image.new("RGB", (8, 11), "blue").save(replacement, "PNG", compress_level=0)
    digest = hashlib.sha256(original.read_bytes()).hexdigest()
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE local_art SET sha256=? WHERE name='known.png'", (digest,))
    stat_before = original.stat()
    assert replacement.stat().st_size == stat_before.st_size
    hashes = _count_hashes(monkeypatch)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    assert (await _get(http, token, etag)).status == 304
    assert len(hashes) == 1

    if replace:
        replacement.replace(original)
    else:
        original.write_bytes(replacement.read_bytes())
    os.utime(original, ns=(stat_before.st_atime_ns, stat_before.st_mtime_ns))
    assert original.stat().st_mtime_ns == stat_before.st_mtime_ns
    assert storage.generation.read_bytes() == _generation(7)
    response = await _get(http, token, etag)
    assert response.status == 200 and "ETag" not in response.headers
    body = await response.json()
    assert {row["name"]: row["sha256"] for row in body["rows"]} == {"art.png": None, "known.png": None}
    assert len(hashes) == 2


async def test_generation_change_during_preparation_prevents_publication(
    hass, enrolled_service, hass_client_no_auth, monkeypatch,
):
    storage, entry, _, token = enrolled_service
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    publish = share_api.ShareLibraryView._published_reply
    changed = False

    async def advance_before_publish(self, *args, **kwargs):
        nonlocal changed
        if not changed:
            changed = True
            await _advance_generation(entry, storage)
        return await publish(self, *args, **kwargs)

    monkeypatch.setattr(share_api.ShareLibraryView, "_published_reply", advance_before_publish)
    response = await _get(http, token, etag)
    assert storage.generation.read_bytes() == _generation(8)
    assert response.status == 503 and "ETag" not in response.headers


async def test_cache_cap_and_reload_close_proof_descriptors(
    hass, enrolled_service, hass_client_no_auth, monkeypatch,
):
    storage, entry, image, token = enrolled_service
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "UPDATE local_art SET sha256=? WHERE name='art.png'",
            (hashlib.sha256(image.read_bytes()).hexdigest(),),
        )
    monkeypatch.setattr(share_digest_cache, "MAX_PROOFS", 1)
    hashes = _count_hashes(monkeypatch)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    assert len(hashes) == 2
    cache = share_api.get_share_context(hass).digest_cache
    (proof,) = cache.proofs.values()
    response = await _get(http, token, etag)
    assert response.status == 304 and len(hashes) == 3
    assert list(cache.proofs.values()) == [proof]
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert proof.file.closed and not cache.proofs
    assert (await _get(http, token, etag)).status == 304
    assert len(hashes) == 5


async def test_observed_generation_rollback_invalidates_runtime_proofs(
    hass, enrolled_service, hass_client_no_auth, monkeypatch,
):
    storage, entry, _, token = enrolled_service
    hashes = _count_hashes(monkeypatch)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    await _advance_generation(entry, storage)
    assert (await _get(http, token, etag)).status == 304
    assert len(hashes) == 2
    storage.generation.write_bytes(_generation(7))
    denied = await _get(http, token, etag)
    assert denied.status == 503 and "ETag" not in denied.headers
    storage.generation.write_bytes(_generation(8))
    assert (await _get(http, token, etag)).status == 503
    assert len(hashes) == 2


@pytest.mark.parametrize("record", ["state", "generation"])
async def test_identical_replacement_gate_record_revokes_proof_until_reenrollment(
    hass, enrolled_service, hass_client_no_auth, monkeypatch, record,
):
    storage, _, _, token = enrolled_service
    hashes = _count_hashes(monkeypatch)
    http = await hass_client_no_auth()
    first = await _get(http, token)
    etag = first.headers["ETag"]
    assert await first.read()
    proof = share_api.get_share_context(hass).digest_cache.proofs["known.png"]
    target = getattr(storage, record)
    original = target.with_name("retained-record")
    data = target.read_bytes()
    target.rename(original)
    target.write_bytes(data)
    target.chmod(0o600)
    assert (await _get(http, token, etag)).status == 503
    assert proof.file.closed
    assert primary_writer._generation_history(hass)[ENROLLMENT_ID] is None
    original.replace(target)
    refusal = await _get(http, token, etag)
    assert refusal.status == 503 and "ETag" not in refusal.headers
    assert len(hashes) == 1


async def test_enrolled_export_uses_shared_generation_and_expires_warm_proofs(
    hass, recovery, enrolled_fixture, hass_client_no_auth, monkeypatch,
):
    storage, output, _, _ = recovery
    _, _, _, token = enrolled_fixture
    hashes = _count_hashes(monkeypatch)
    http = await hass_client_no_auth()
    etag = (await _get(http, token)).headers["ETag"]
    assert (await _get(http, token, etag)).status == 304 and len(hashes) == 1
    proof = share_api.get_share_context(hass).digest_cache.proofs["known.png"]
    exported = await hass.services.async_call(DOMAIN, "export_now", {}, blocking=True, return_response=True)
    assert exported["exported"] and (output / "library.json").is_file()
    assert storage.generation.read_bytes() == _generation(8)
    assert (await _get(http, token, etag)).status == 304 and len(hashes) == 2
    assert proof.file.closed
    assert (await _get(http, token, etag)).status == 304 and len(hashes) == 2
