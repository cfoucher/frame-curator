"""Offline Primary identity, provenance, and additive write contracts."""

import asyncio
import hashlib
import sqlite3
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from homeassistant.setup import async_setup_component

from custom_components.frame_curator import index as index_module
from custom_components.frame_curator import library_db, replica, verified_artwork
from custom_components.frame_curator.const import (
    CONF_FOCUS_BACKFILL,
    CONF_INBOX_DIR,
    CONF_INTERNAL_KEY,
    CONF_KIND,
    CONF_LIBRARY_DIR,
    CONF_ROLE,
    DOMAIN,
    KIND_LIBRARY,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.curator import ContentCurator
from custom_components.frame_curator.database import sqlite_connection
from custom_components.frame_curator.export import restore_export, write_export
from custom_components.frame_curator.library_guard import curator_lock
from custom_components.frame_curator.roles import LIBRARY_RUNTIME_KEY
from custom_components.frame_curator.share_auth import new_key
from tests.ha_helpers import MockConfigEntry

pytestmark = pytest.mark.no_library
CONTENTS = b"synthetic artwork"
DIGEST = hashlib.sha256(CONTENTS).hexdigest()
NAME = "Art.jpg"


class _TestAuthority:
    """Fixture authority. Simulate admission, revocation, and a writer generation."""

    def __init__(self):
        self.reading = False
        self.visible_generation = 1
        self.available = True

    def try_read(self):
        if not self.available or self.reading:
            return None
        self.reading = True
        return self

    def generation(self):
        return self.visible_generation if self.reading and self.available else None

    def release(self):
        assert self.reading
        self.reading = False


async def _prepared_lookup(prepared, identities):
    async with prepared.async_read_guard() as guard:
        return None if guard is None else await guard.async_lookup_many(identities)


@pytest.fixture
async def primary(hass, tmp_path, aioclient_mock):
    hass.config.config_dir = str(tmp_path)
    assert await async_setup_component(hass, "http", {})
    secret, _ = new_key("test", internal=True)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY, CONF_INTERNAL_KEY: secret},
        options={
            CONF_LIBRARY_DIR: str(tmp_path / "library"),
            CONF_INBOX_DIR: str(tmp_path / "inbox"),
            CONF_FOCUS_BACKFILL: False,
        },
    )
    entry.add_to_hass(hass)
    aioclient_mock.get("http://127.0.0.1:8123/api/frame_curator/share/library", status=304)
    with patch("custom_components.frame_curator.library_runtime.CACHE_DIR", tmp_path / "cache"):
        assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = entry.runtime_data
    await asyncio.gather(*list(runtime.sync._tasks))
    return entry, runtime.primary


def _add_row(state, name=NAME, *, contents=CONTENTS, tags="First", specified="First", ai=""):
    path = Path(state.library_dir) / name
    if contents is not None:
        path.write_bytes(contents)
    with sqlite_connection(state.db_path) as conn:
        conn.execute(
            "INSERT INTO local_art (file_path, tags, specified_tags, ai_tags, description, "
            "processed_at, width, height, file_size, sha256, focus, ai_tagged_at, "
            "legacy_playlist_marker, is_favorite) VALUES (?, ?, ?, ?, 'caption', "
            "'2026-01-01T11:00:00', 100, 200, 500, 'stale hint', '{\"box\":[0,0,1,1]}', "
            "'2026-01-02T11:00:00', 2, 1)",
            (str(path), tags, specified, ai),
        )
    return path


def _row(state, name=NAME):
    with sqlite_connection(state.db_path) as conn:
        result = conn.execute("SELECT * FROM local_art WHERE name=?", (name,))
        return dict(zip([column[0] for column in result.description], result.fetchone(), strict=True))


def _cap(hass, entry):
    capability = verified_artwork.get_verified_artwork(hass, entry.entry_id)
    assert capability is not None
    return capability


async def test_resolution_requires_explicit_loaded_primary_library(hass, primary):
    entry, _ = primary
    capability = _cap(hass, entry)
    assert verified_artwork.get_verified_artwork(hass, "wrong entry") is None
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_ROLE: ROLE_CLIENT})
    assert verified_artwork.get_verified_artwork(hass, entry.entry_id) is None
    async with capability.async_guard(external_writers_excluded=True) as guard:
        assert (await guard.async_read_exact(NAME)).status == "unknown"


async def test_exact_name_and_complete_byte_lookup(hass, primary):
    entry, state = primary
    capability = _cap(hass, entry)
    async with capability.async_guard(external_writers_excluded=True) as guard:
        empty = await guard.async_find_content(DIGEST, len(CONTENTS))
        assert (empty.status, empty.rows_examined) == ("absent", 0)
        _add_row(state)
        assert (await guard.async_read_exact("art.jpg")).status == "absent"
        assert (await guard.async_read_exact("../Art.jpg")).status == "unknown"
        exact = await guard.async_read_exact(NAME)
        assert (exact.status, exact.artwork.name, exact.artwork.sha256, exact.artwork.size) == (
            "unique", NAME, DIGEST, len(CONTENTS)
        )
        match = await guard.async_find_content(DIGEST, len(CONTENTS))
        assert (match.status, match.artwork, match.rows_examined) == ("unique", exact.artwork, 1)
        assert (await guard.async_find_content(DIGEST, len(CONTENTS) + 1)).status == "absent"
        _add_row(state, "copy.jpg")
        assert (await guard.async_find_content(DIGEST, len(CONTENTS))).status == "ambiguous"
        with sqlite_connection(state.db_path) as conn:
            conn.execute("UPDATE local_art SET name=NULL WHERE name='copy.jpg'")
        assert (await guard.async_find_content(DIGEST, len(CONTENTS))).status == "ambiguous"


def _identity(contents):
    return hashlib.sha256(contents).hexdigest(), len(contents)


@pytest.mark.parametrize("change", ["add", "remove", "replace", "epoch", "generation", "frame", "tag", "frame-db"])
async def test_prepared_gallery_binds_the_fresh_card_index(hass, primary, tmp_path, monkeypatch, change):
    entry, state = primary
    cap = _cap(hass, entry)
    authority = _TestAuthority()
    prepared = cap.enable_prepared_artwork(authority)
    _add_row(state, tags="First, Other", specified="First, Other")
    identity = _identity(CONTENTS)
    assert await prepared.async_prepare_slice(1, (identity[1],)) == "ready"
    assert prepared.covers(cap)
    assert not prepared.covers(None)
    async with prepared.async_read_guard() as guard:
        proofs = await guard.async_lookup_many((identity,))
        art = proofs[identity].artwork
        matches = await guard.async_combined_tag_matches(" FIRST ")
        assert guard.trusted_generation() == 1
        assert guard.gallery_binding("frame-a", matches, ()) is None
        binding = guard.gallery_binding("frame-a", matches, (art,))
        assert binding
    assert guard.trusted_generation() is None
    assert guard.gallery_binding("frame-a", matches, (art,)) is None
    async with prepared.async_read_guard() as next_guard:
        assert next_guard.gallery_binding("frame-a", matches, (art,)) is None

    library = entry.runtime_data
    library.replica_path = str(tmp_path / "gallery-replica.db")
    row = {
        "name": NAME, "tags": "First, Other", "sha256": identity[0],
        "file_size": identity[1], "revision": art.revision,
    }

    def apply(rows, epoch=art.epoch):
        with sqlite_connection(library.replica_path) as conn:
            replica.ensure_replica_schema(conn)
            replica.apply_changes(conn, {"full": True, "epoch": epoch, "revision": art.revision, "rows": rows})

    apply([row])
    frame = SimpleNamespace(
        library=library, db_path=str(tmp_path / "gallery-frame.db"),
        playlist=lambda: SimpleNamespace(names=[NAME], cursor=0),
        rule=lambda: "first", saved_link=lambda: {"id": "saved"}, async_add_listener=Mock(),
    )
    monkeypatch.setattr(index_module, "_frame", lambda *_: frame)
    signed = Mock(side_effect=lambda _hass, kind, name, **_kwargs: f"/{kind}/{name}")
    monkeypatch.setattr(index_module, "signed_local_url", signed)

    async def read(entry_id="frame-a", tag="first", bound=True):
        connection = SimpleNamespace(send_result=Mock(), send_error=Mock(), refresh_token_id="token")
        request = {"id": 1, "entry_id": entry_id}
        if bound:
            request["gallery"] = {"tag": tag, "binding": binding}
        await index_module.websocket_index.__wrapped__(hass, connection, request)
        return connection

    ordinary = await read(bound=False)
    assert [item["id"] for item in ordinary.send_result.call_args.args[1]["items"]] == [NAME]
    stable = await read()
    result = stable.send_result.call_args.args[1]
    assert result["gallery"] == {"tag": "first", "binding": binding}
    assert [item["id"] for item in result["items"] if "first" in item["tags"]] == [NAME]
    assert result["frame"]["playlist"] == [NAME]
    assert result["frame"]["saved"] == {"id": "saved"}

    if change == "add":
        apply([row, row | {"name": "Unexpected.jpg", "sha256": "b" * 64}])
    elif change == "remove":
        apply([])
    elif change == "replace":
        apply([row | {"sha256": "a" * 64}])
    elif change == "epoch":
        apply([row], epoch="replaced")
    elif change == "generation":
        authority.visible_generation += 1
        assert await prepared.async_prepare_slice(2, (identity[1],)) == "ready"
    elif change == "frame-db":
        Path(frame.db_path).unlink()
    signed.reset_mock()
    denied = await read(entry_id="frame-b" if change == "frame" else "frame-a",
                        tag="other" if change == "tag" else "first")
    denied.send_result.assert_not_called()
    assert denied.send_error.call_args.args[1] == "gallery_unavailable"
    signed.assert_not_called()
    if change == "frame-db":
        assert not Path(frame.db_path).exists()
    assert (await read(bound=False)).send_result.called


async def test_prepared_387_mib_uses_bounded_slices_and_never_hashes_on_lookup(hass, primary, monkeypatch):
    entry, state = primary
    cap = _cap(hass, entry)
    authority = _TestAuthority()
    prepared = cap.enable_prepared_artwork(authority)
    # 72 equal-size, different files. Duplicate one through an unnamed row.
    size = 387 * 1024 * 1024 // 72
    identities = []
    for index in range(72):
        contents = index.to_bytes(1) * size
        identities.append(_identity(contents))
        _add_row(state, f"art-{index:02}.jpg", contents=contents)
    _add_row(state, "duplicate.jpg", contents=b"\0" * size)
    with sqlite_connection(state.db_path) as conn:
        conn.execute("UPDATE local_art SET name=NULL WHERE name='duplicate.jpg'")
    _add_row(state, "skipped.jpg", contents=b"skipped")
    queries = (*identities, ("a" * 64, size))

    original = verified_artwork._Inventory.digest
    charged = []

    def _record(inventory, name, version):
        value = original(inventory, name, version)
        charged.append(version.st_size)
        return value

    monkeypatch.setattr(verified_artwork._Inventory, "digest", _record)
    assert await _prepared_lookup(prepared, queries) is None
    assert not charged
    async with cap.async_guard(external_writers_excluded=True) as guard:
        assert await guard.async_lookup_many(queries) is None
    charged.clear()

    started = time.monotonic()
    slices = []
    for _ in range(16):
        before = len(charged)
        status = await prepared.async_prepare_slice(1, (size,))
        slices.append(sum(charged[before:]))
        assert status in ("pending", "ready")
        assert not authority.reading
        if status == "ready":
            break
    elapsed = time.monotonic() - started
    assert status == "ready"
    assert len(slices) == 4
    assert max(slices) <= 128 * 1024 * 1024
    assert sum(slices) == 73 * size

    started = time.monotonic()
    latencies = []
    for _ in range(12):
        start = time.monotonic()
        results = await _prepared_lookup(prepared, queries)
        latencies.append(time.monotonic() - start)
        assert results[queries[0]].status == "ambiguous"
        assert results[queries[1]].artwork.name == "art-01.jpg"
        assert results[queries[-1]].status == "absent"
        assert {result.rows_examined for result in results.values()} == {74}
    assert time.monotonic() - started < 5
    assert sum(charged) == sum(slices)
    print(f"prepared 387 MiB: warmup {elapsed:.3f}s, slice bytes {slices}, "
          f"lookup {min(latencies) * 1000:.1f}–{max(latencies) * 1000:.1f}ms, 0 artwork bytes per lookup")


@pytest.mark.parametrize("loss", ["same-generation", "generation", "epoch", "revision", "missing", "skipped", "provenance"])
async def test_prepared_read_invalidates_view_on_loss(hass, primary, monkeypatch, loss):
    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    path = _add_row(state)
    skipped = _add_row(state, "skipped.jpg", contents=b"x")
    sizes = (len(CONTENTS),)
    identities = (_identity(CONTENTS),)
    assert await prepared.async_prepare_slice(1, sizes) == "ready"
    assert (await _prepared_lookup(prepared, identities))[identities[0]].status == "unique"

    if loss == "same-generation":
        authority.available = False
        assert await _prepared_lookup(prepared, identities) is None
        authority.available = True
        assert await prepared.async_prepare_slice(2, sizes) == "unknown"
        authority.visible_generation += 1
        assert await prepared.async_prepare_slice(3, sizes) == "ready"
        return
    if loss == "generation":
        authority.visible_generation += 1
    elif loss == "missing":
        path.unlink()
    elif loss == "skipped":
        skipped.write_bytes(CONTENTS)
    else:
        query = {
            "epoch": "UPDATE library_meta SET value='replacement' WHERE key='epoch'",
            "revision": "UPDATE local_art SET revision=revision + 1 WHERE name='skipped.jpg'",
            "provenance": f"UPDATE local_art SET ai_tags=x'AA' WHERE name='{NAME}'",
        }[loss]
        with sqlite_connection(state.db_path) as conn:
            conn.execute(query)

    def _unexpected(*_args):
        pytest.fail("A prepared read must not hash artwork")

    monkeypatch.setattr(verified_artwork._Inventory, "digest", _unexpected)
    assert await _prepared_lookup(prepared, identities) is None
    if loss == "generation":
        authority.visible_generation -= 1
        assert await _prepared_lookup(prepared, identities) is None
    elif loss == "provenance":
        with sqlite_connection(state.db_path) as conn:
            conn.execute("UPDATE local_art SET ai_tags='' WHERE name=?", (NAME,))
        assert await _prepared_lookup(prepared, identities) is None
    elif loss == "skipped":
        monkeypatch.undo()
        authority.visible_generation += 1
        assert await prepared.async_prepare_slice(2, sizes) == "ready"
        assert (await _prepared_lookup(prepared, identities))[identities[0]].status == "ambiguous"


async def test_prepared_slice_budget_and_generation_cover_retries(hass, primary, monkeypatch):
    from custom_components.frame_curator import prepared_artwork

    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    _add_row(state)
    _add_row(state, "other.jpg", contents=b"x" * len(CONTENTS))
    monkeypatch.setattr(verified_artwork, "_MAX_HASH_BYTES", len(CONTENTS))
    monkeypatch.setattr(prepared_artwork, "_MAX_SLICES", 1)
    original = verified_artwork._Inventory.digest
    charged = []

    def _record(inventory, name, version):
        charged.append(name)
        return original(inventory, name, version)

    monkeypatch.setattr(verified_artwork._Inventory, "digest", _record)
    sizes = (len(CONTENTS),)
    assert await prepared.async_prepare_slice(1, sizes) == "unknown"
    assert await prepared.async_prepare_slice(1, sizes) == "unknown"
    assert await _prepared_lookup(prepared, (_identity(CONTENTS),)) is None
    assert charged == [NAME]

    monkeypatch.setattr(prepared_artwork, "_MAX_SLICES", 2)
    assert await prepared.async_prepare_slice(2, sizes) == "pending"
    assert await prepared.async_prepare_slice(3, sizes) == "busy"
    authority.visible_generation += 1
    assert await prepared.async_prepare_slice(2, sizes) == "unknown"
    assert charged == [NAME, NAME]
    assert await prepared.async_prepare_slice(3, sizes) == "pending"
    assert await prepared.async_prepare_slice(3, sizes) == "ready"


async def test_prepared_read_is_scoped_and_rechecks_before_return(hass, primary, monkeypatch):
    entry, state = primary
    authority = _TestAuthority()
    cap = _cap(hass, entry)
    prepared = cap.enable_prepared_artwork(authority)
    _add_row(state)
    assert await prepared.async_prepare_slice(1, (len(CONTENTS),)) == "ready"
    identities = (_identity(CONTENTS),)
    async with curator_lock(hass):
        assert await _prepared_lookup(prepared, identities) is None
    async with prepared.async_read_guard() as guard:
        assert authority.reading and guard.still_trusted()
        assert await asyncio.create_task(guard.async_lookup_many(identities)) is None
        assert await guard.async_lookup_many((_identity(b"uncached size"),)) is None
        original = verified_artwork._Inventory.stat

        def _withdraw(inventory, name):
            authority.available = False
            return original(inventory, name)

        monkeypatch.setattr(verified_artwork._Inventory, "stat", _withdraw)
        assert await guard.async_lookup_many(identities) is None
        assert not guard.still_trusted()
    authority.available = True
    assert not authority.reading and not guard.still_trusted()
    assert await _prepared_lookup(prepared, identities) is None
    assert cap.enable_prepared_artwork(authority) is prepared
    with pytest.raises(RuntimeError):
        cap.enable_prepared_artwork(_TestAuthority())


async def test_prepared_cancellation_keeps_exclusion_and_discards_demand(hass, primary, monkeypatch):
    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    _add_row(state)
    sizes = (len(CONTENTS),)
    first_digest = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = verified_artwork._Inventory.digest
    calls = []

    def _pause(inventory, name, version):
        calls.append(name)
        loop.call_soon_threadsafe(first_digest.set)
        assert release.wait(5)
        return original(inventory, name, version)

    monkeypatch.setattr(verified_artwork._Inventory, "digest", _pause)
    job = asyncio.create_task(prepared.async_prepare_slice(1, sizes))
    try:
        await asyncio.wait_for(first_digest.wait(), 5)
        job.cancel()
        await asyncio.sleep(0)
        assert not job.done()
        assert authority.reading and curator_lock(hass).locked()
        assert await _prepared_lookup(prepared, (_identity(CONTENTS),)) is None
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await job
    assert not authority.reading and not curator_lock(hass).locked()
    assert await prepared.async_prepare_slice(1, sizes) == "unknown"
    assert await _prepared_lookup(prepared, (_identity(CONTENTS),)) is None
    assert calls == [NAME]


async def test_prepared_deadline_counts_initial_contention_and_retries(hass, primary, monkeypatch):
    from custom_components.frame_curator import prepared_artwork

    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    _add_row(state)
    sizes = (len(CONTENTS),)
    clock = [1.0]
    monkeypatch.setattr(prepared_artwork, "monotonic", lambda: clock[0])
    async with curator_lock(hass):
        assert await prepared.async_prepare_slice(1, sizes) == "busy"
    clock[0] = 31.0
    assert await prepared.async_prepare_slice(1, sizes) == "unknown"
    assert await _prepared_lookup(prepared, (_identity(CONTENTS),)) is None
    assert await prepared.async_prepare_slice(2, sizes) == "ready"

    async with prepared.async_read_guard() as guard:
        assert await guard.async_lookup_many((_identity(CONTENTS),)) is not None
        clock[0] = 35.0
        assert not guard.still_trusted()
        assert await guard.async_lookup_many((_identity(CONTENTS),)) is None


async def test_prepared_busy_or_cold_read_never_holds_a_lease(hass, primary):
    entry, _ = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    async with prepared.async_read_guard() as guard:
        assert guard is None
        assert not authority.reading


async def test_prepared_requires_a_lease_authority_to_opt_in(hass, primary):
    entry, _ = primary
    cap = _cap(hass, entry)
    with pytest.raises(TypeError):
        cap.enable_prepared_artwork(True)
    assert cap.enable_prepared_artwork(_TestAuthority()) is not None


@pytest.mark.parametrize("operation", ["slice", "lookup"])
async def test_prepared_admission_does_not_wait_for_curator_handoff(hass, primary, operation):
    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    _add_row(state)
    sizes = (len(CONTENTS),)
    query = (_identity(CONTENTS),)
    assert await prepared.async_prepare_slice(1, sizes) == "ready"
    lock = curator_lock(hass)
    queued = asyncio.Event()
    acquired = asyncio.Event()

    async def writer():
        queued.set()
        async with lock:
            assert not authority.reading
            acquired.set()

    async with lock:
        job = asyncio.create_task(writer())
        await queued.wait()
    try:
        assert not lock.locked()
        assert not acquired.is_set()
        if operation == "slice":
            assert await prepared.async_prepare_slice(2, sizes) == "busy"
        else:
            assert await _prepared_lookup(prepared, query) is None
        assert not acquired.is_set()
        assert not authority.reading
    finally:
        await job
    assert acquired.is_set()
    if operation == "slice":
        assert await prepared.async_prepare_slice(2, sizes) == "ready"
    else:
        assert (await _prepared_lookup(prepared, query))[query[0]].status == "unique"


@pytest.mark.parametrize("invalid_sizes", [(), (len(CONTENTS), len(CONTENTS)), (False,), [len(CONTENTS)], (1,)])
async def test_prepared_invalid_retry_consumes_admitted_demand(hass, primary, monkeypatch, invalid_sizes):
    entry, state = primary
    prepared = _cap(hass, entry).enable_prepared_artwork(_TestAuthority())
    _add_row(state)
    _add_row(state, "other.jpg", contents=b"x" * len(CONTENTS))
    monkeypatch.setattr(verified_artwork, "_MAX_HASH_BYTES", len(CONTENTS))
    sizes = (len(CONTENTS),)

    assert await prepared.async_prepare_slice(1, sizes) == "pending"
    assert await prepared.async_prepare_slice(1, invalid_sizes) == "unknown"
    assert await prepared.async_prepare_slice(1, sizes) == "unknown"
    assert await _prepared_lookup(prepared, (_identity(CONTENTS),)) is None


async def test_prepared_invalid_concurrent_retry_prevents_publication(hass, primary, monkeypatch):
    entry, state = primary
    prepared = _cap(hass, entry).enable_prepared_artwork(_TestAuthority())
    _add_row(state)
    sizes = (len(CONTENTS),)
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = verified_artwork._Inventory.digest

    def _pause(inventory, name, version):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return original(inventory, name, version)

    monkeypatch.setattr(verified_artwork._Inventory, "digest", _pause)
    job = asyncio.create_task(prepared.async_prepare_slice(1, sizes))
    try:
        await asyncio.wait_for(started.wait(), 5)
        assert await prepared.async_prepare_slice(1, ()) == "unknown"
        assert await prepared.async_prepare_slice(2, sizes) == "busy"
    finally:
        release.set()
        await job
    assert job.result() == "unknown"
    assert await prepared.async_prepare_slice(1, sizes) == "unknown"
    assert await _prepared_lookup(prepared, (_identity(CONTENTS),)) is None
    assert await prepared.async_prepare_slice(2, sizes) == "ready"


@pytest.mark.parametrize("operation", ["slice", "lookup"])
async def test_prepared_worker_deadline_does_not_revoke_generation(hass, primary, monkeypatch, operation):
    from custom_components.frame_curator import prepared_artwork

    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    _add_row(state)
    sizes = (len(CONTENTS),)
    query = (_identity(CONTENTS),)
    clock = [1.0]
    monkeypatch.setattr(prepared_artwork, "monotonic", lambda: clock[0])
    assert await prepared.async_prepare_slice(1, sizes) == "ready"
    original = verified_artwork._Inventory.stat

    def _expire(inventory, name):
        clock[0] = 32.0
        return original(inventory, name)

    with monkeypatch.context() as patch_clock:
        patch_clock.setattr(verified_artwork._Inventory, "stat", _expire)
        if operation == "slice":
            assert await prepared.async_prepare_slice(2, sizes) == "unknown"
        else:
            assert await _prepared_lookup(prepared, query) is None
    if operation == "slice":
        assert await prepared.async_prepare_slice(2, sizes) == "unknown"
    assert (await _prepared_lookup(prepared, query))[query[0]].status == "unique"
    assert await prepared.async_prepare_slice(3, sizes) == "ready"
    assert authority.visible_generation == 1


async def test_prepared_rechecks_lease_with_both_guards_before_submission(hass, primary, monkeypatch):
    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    _add_row(state)
    observed = []

    def _generation():
        # Trust disappears as the curator guard enters, before worker submission.
        return None if curator_lock(hass).locked() else 1

    original = verified_artwork._Inventory.digest

    def _record(inventory, name, version):
        observed.append(name)
        return original(inventory, name, version)

    monkeypatch.setattr(authority, "generation", _generation)
    monkeypatch.setattr(verified_artwork._Inventory, "digest", _record)
    assert await prepared.async_prepare_slice(1, (len(CONTENTS),)) == "unknown"
    assert not observed


async def test_prepared_evidence_is_bounded_and_does_not_trust_db_replacement(hass, primary, monkeypatch):
    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    _add_row(state)
    sizes = (len(CONTENTS),)
    query = (_identity(CONTENTS),)
    assert await prepared.async_prepare_slice(1, sizes) == "ready"
    with monkeypatch.context() as patch_bounds:
        patch_bounds.setattr(verified_artwork, "_MAX_IDENTITY_EVIDENCE_BYTES", 1)
        assert await _prepared_lookup(prepared, query) is None
    authority.visible_generation += 1
    assert await prepared.async_prepare_slice(2, sizes) == "ready"
    db_path = Path(state.db_path)
    duplicate = db_path.with_name("replacement.db")
    with sqlite_connection(db_path) as original, sqlite_connection(duplicate) as new:
        original.backup(new)
    duplicate.replace(db_path)
    assert await _prepared_lookup(prepared, query) is None


async def test_prepared_final_check_revokes_a_previously_successful_read(hass, primary):
    entry, state = primary
    authority = _TestAuthority()
    prepared = _cap(hass, entry).enable_prepared_artwork(authority)
    _add_row(state)
    sizes = (len(CONTENTS),)
    query = (_identity(CONTENTS),)
    assert await prepared.async_prepare_slice(1, sizes) == "ready"
    async with prepared.async_read_guard() as guard:
        assert await guard.async_lookup_many(query) is not None
        authority.available = False
        assert not guard.still_trusted()
        authority.available = True
        assert not guard.still_trusted()
    assert await _prepared_lookup(prepared, query) is None


async def test_batch_lookup_matches_single_lookups(hass, primary):
    entry, state = primary
    _add_row(state)
    _add_row(state, "copy.jpg")
    old, new = b"old image", b"new image"
    replaced = _add_row(state, "replaced.jpg", contents=old)
    with sqlite_connection(state.db_path) as conn:
        conn.execute("UPDATE local_art SET sha256=?, file_size=? WHERE name='replaced.jpg'", _identity(old))
        conn.execute("UPDATE local_art SET name=NULL WHERE name='copy.jpg'")
    replaced.write_bytes(new)
    identities = (_identity(CONTENTS), _identity(old), _identity(new))
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        batch = await guard.async_lookup_many(identities)
        assert batch == {key: await guard.async_find_content(*key) for key in identities}
    assert [(result.status, result.rows_examined) for result in batch.values()] == [
        ("ambiguous", 3), ("absent", 3), ("unique", 3),
    ]
    assert batch[_identity(new)].artwork.name == "replaced.jpg"


@pytest.mark.parametrize("incomplete", ["missing", "nameless", "rows", "directory", "hash", "evidence", "executor"])
async def test_batch_lookup_discards_all_results_on_incomplete_scan(hass, primary, monkeypatch, incomplete):
    entry, state = primary
    first_path = _add_row(state)
    other = b"another image"
    other_path = _add_row(state, "other.jpg", contents=None if incomplete == "missing" else other)
    if incomplete == "nameless":
        with sqlite_connection(state.db_path) as conn:
            conn.execute("UPDATE local_art SET name=NULL WHERE name='other.jpg'")
    elif incomplete not in {"missing", "executor"}:
        one_row = max(len(str(path).encode()) + len(path.name) + len("First") * 2 for path in (first_path, other_path))
        bound, limit = {
            "rows": ("_MAX_ROWS", 1),
            "directory": ("_MAX_DIRECTORY_ENTRIES", 1),
            "hash": ("_MAX_HASH_BYTES", len(CONTENTS)),
            "evidence": ("_MAX_IDENTITY_EVIDENCE_BYTES", one_row),
        }[incomplete]
        monkeypatch.setattr(verified_artwork, bound, limit, raising=False)

    identities = (_identity(CONTENTS), _identity(other))
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        if incomplete == "executor":
            # Allow the real HA fixture to flush storage after the probe.
            with patch.object(hass, "async_add_executor_job", side_effect=RuntimeError("executor unavailable")):
                assert await guard.async_lookup_many(identities) is None
            return
        assert await guard.async_lookup_many(identities) is None
        if incomplete == "evidence":
            assert (await guard.async_find_content(*_identity(CONTENTS))).status == "unique"
            assert (await guard.async_find_content(*_identity(other))).status == "unique"


@pytest.mark.parametrize(
    "first_bytes,second_bytes,replacement,initial_status",
    [
        pytest.param(CONTENTS, b"unrelated", b"X" * len(CONTENTS), "unique", id="unique-copy-changes"),
        pytest.param(b"X" * len(CONTENTS), CONTENTS, CONTENTS, "unique", id="nonmatch-becomes-second-copy"),
        pytest.param(b"X" * len(CONTENTS), b"unrelated", CONTENTS, "absent", id="nonmatch-becomes-only-copy"),
        pytest.param(b"X", b"unrelated", CONTENTS, "absent", id="skipped-size-becomes-only-copy"),
        pytest.param(CONTENTS, CONTENTS, b"X" * len(CONTENTS), "ambiguous", id="one-of-two-copies-changes"),
    ],
)
async def test_batch_lookup_discards_results_when_an_earlier_file_changes(
    hass, primary, monkeypatch, first_bytes, second_bytes, replacement, initial_status,
):
    entry, state = primary
    first = _add_row(state, contents=first_bytes)
    _add_row(state, "second.jpg", contents=second_bytes)
    other = b"another image"
    _add_row(state, "other.jpg", contents=other)
    original = verified_artwork._Inventory.digest
    identities = (_identity(CONTENTS), _identity(other))

    def _replace_first(inventory, name, version):
        digest = original(inventory, name, version)
        if name == "other.jpg":
            first.write_bytes(replacement)
        return digest

    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        before = await guard.async_lookup_many(identities)
        assert before[identities[0]].status == initial_status
        monkeypatch.setattr(verified_artwork._Inventory, "digest", _replace_first)
        assert await guard.async_lookup_many(identities) is None


async def test_batch_lookup_requires_bounded_unique_tuples_and_an_active_file_guard(hass, primary, monkeypatch):
    entry, _ = primary
    key = _identity(CONTENTS)
    capability = _cap(hass, entry)
    submissions = 0
    original = hass.async_add_executor_job

    def _count(*args):
        nonlocal submissions
        submissions += 1
        return original(*args)

    monkeypatch.setattr(hass, "async_add_executor_job", _count)
    async with capability.async_guard(external_writers_excluded=True) as guard:
        assert await guard.async_lookup_many(()) == {}
        invalid = (
            [key], (key, key), ([*key],), ((key[0],),), (("A" * 64, key[1]),),
            ((key[0], True),), ((key[0], 0),), ((key[0], 21 * 1024 * 1024),),
            tuple(_identity(i.to_bytes(2)) for i in range(513)),
        )
        for identities in invalid:
            assert await guard.async_lookup_many(identities) is None
    assert await guard.async_lookup_many((key,)) is None
    async with capability.async_guard() as unverified:
        assert await unverified.async_lookup_many((key,)) is None
    assert submissions == 0


async def test_batch_lookup_scans_ten_thousand_rows_once(hass, primary, monkeypatch):
    entry, state = primary
    root = Path(state.library_dir)

    def rows():
        for index in range(10_000):
            name = f"{index}.jpg"
            path = root / name
            path.write_bytes(index.to_bytes(5 if index == 9999 else 4))
            yield name, str(path)

    with sqlite_connection(state.db_path) as conn:
        conn.executemany("INSERT INTO local_art (name, file_path) VALUES (?, ?)", rows())

    operations = Counter()
    opened = Counter()
    checked_versions = Counter()
    original_db = verified_artwork._locked_db
    original_inventory = verified_artwork._inventory
    original_open = verified_artwork.open_regular_local_file
    original_stat = verified_artwork._Inventory.stat

    def trace(sql):
        if sql.endswith("FROM local_art ORDER BY rowid"):
            operations["row scans"] += 1

    @contextmanager
    def traced_db(cap, **kwargs):
        with original_db(cap, **kwargs) as conn:
            operations["transactions"] += 1
            conn.set_trace_callback(trace)
            yield conn

    def counted_inventory(cap):
        operations["directory scans"] += 1
        return original_inventory(cap)

    def counted_open(path, **kwargs):
        opened[path.name] += 1
        return original_open(path, **kwargs)

    def counted_stat(inventory, name):
        checked_versions[name] += 1
        return original_stat(inventory, name)

    monkeypatch.setattr(verified_artwork, "_locked_db", traced_db)
    monkeypatch.setattr(verified_artwork, "_inventory", counted_inventory)
    monkeypatch.setattr(verified_artwork, "open_regular_local_file", counted_open)
    monkeypatch.setattr(verified_artwork._Inventory, "stat", counted_stat)
    identities = tuple(_identity(i.to_bytes(4)) for i in range(512))
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        batch = await guard.async_lookup_many(identities)

    assert tuple(batch) == identities
    for index, result in enumerate(batch.values()):
        assert (result.status, result.rows_examined, result.artwork.name) == ("unique", 10_000, f"{index}.jpg")
    assert operations == {"transactions": 1, "directory scans": 1, "row scans": 1}
    assert opened == {f"{index}.jpg": 1 for index in range(9_999)}
    assert checked_versions == {f"{index}.jpg": 2 + int(index < 9999) for index in range(10_000)}


@pytest.mark.parametrize("incomplete", ["missing", "symlink", "nameless", "bad-root", "limit", "outside-writer"])
async def test_incomplete_coverage_cannot_prove_absence(hass, primary, monkeypatch, incomplete):
    entry, state = primary
    capability = _cap(hass, entry)
    root = Path(state.library_dir)
    if incomplete == "missing":
        _add_row(state, contents=None)
    elif incomplete == "symlink":
        path = _add_row(state, contents=None)
        target = root.parent / "target.jpg"
        target.write_bytes(CONTENTS)
        path.symlink_to(target)
    elif incomplete == "nameless":
        _add_row(state)
        with sqlite_connection(state.db_path) as conn:
            conn.execute("UPDATE local_art SET name=NULL")
    elif incomplete == "bad-root":
        root.rmdir()
    elif incomplete == "limit":
        _add_row(state)
        monkeypatch.setattr(verified_artwork, "_MAX_ROWS", 0)
    async with capability.async_guard(external_writers_excluded=incomplete != "outside-writer") as guard:
        assert (await guard.async_find_content(DIGEST, len(CONTENTS))).status == "unknown"


async def test_primary_combined_matches_include_ai_only_before_replica_sync(hass, primary, monkeypatch):
    entry, state = primary
    _add_row(state, tags=" Sea   View , Coast", specified="Coast", ai="Sea View")
    _add_row(state, "second.jpg", tags="seaside view", specified="seaside view")
    _add_row(state, "third.jpg", tags="sea view", specified="sea view", ai="blue")
    with sqlite_connection(entry.runtime_data.replica_path) as conn:
        assert not conn.execute("SELECT 1 FROM replica").fetchall()
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        result = await guard.async_combined_tag_matches("SEA VIEW")
        assert result.status == "complete"
        assert [(row.name, row.combined_tags, row.specified_tags, row.ai_tags) for row in result.matches] == [
            (NAME, " Sea   View , Coast", "Coast", "Sea View"),
            ("third.jpg", "sea view", "sea view", "blue"),
        ]
        empty = await guard.async_combined_tag_matches("no matches")
        assert (empty.status, empty.matches) == ("complete", ())
        with sqlite_connection(state.db_path) as conn:
            conn.execute("UPDATE local_art SET name=NULL WHERE name='third.jpg'")
        unreadable = await guard.async_combined_tag_matches("SEA VIEW")
        assert (unreadable.status, unreadable.matches) == ("unknown", ())
        monkeypatch.setattr(verified_artwork, "_MAX_ROWS", 1)
        assert (await guard.async_combined_tag_matches("no matches")).status == "unknown"


async def test_combined_scan_bounds_unmatched_provenance(hass, primary):
    entry, state = primary
    origin = ",".join(f"{i:02}" + "x" * 78 for i in range(50))
    assert 4200 * len(origin.encode()) * 2 > 32 * 1024 * 1024
    with sqlite_connection(state.db_path) as conn:
        conn.executemany(
            "INSERT INTO local_art (name, file_path, tags, specified_tags, ai_tags) VALUES (?, ?, ?, ?, ?)",
            ((f"{i}.jpg", f"{state.library_dir}/{i}.jpg", origin, origin, origin) for i in range(4200)),
        )
    async with _cap(hass, entry).async_guard() as guard:
        result = await guard.async_combined_tag_matches("absent")
    assert (result.status, result.matches, result.rows_examined) == ("unknown", (), None)


async def test_raw_utf8_bounds_apply_before_normalization(hass, primary, monkeypatch):
    entry, state = primary
    _add_row(state)
    original = verified_artwork.normalize_analysis_tags
    received = []

    def _record(tags):
        received.extend(tags)
        return original(tags)

    monkeypatch.setattr(verified_artwork, "normalize_analysis_tags", _record)
    overlong = "\u00a0" * 35_000 + "sea"
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        artwork = (await guard.async_read_exact(NAME)).artwork
        assert (await guard.async_combined_tag_matches(overlong)).status == "unknown"
        assert (await guard.async_add_specified(artwork, [overlong])).status == "conflict"
    assert received == []
    assert _row(state)["specified_tags"] == "First"


async def test_forged_match_key_cannot_hide_a_new_ai_only_match(hass, primary):
    entry, state = primary
    _add_row(state)
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        artwork = (await guard.async_read_exact(NAME)).artwork
        preview = await guard.async_combined_tag_matches("sea")
        assert preview.matches == ()
        _add_row(state, "other.jpg", contents=b"distinct", tags="sea", specified="", ai="sea")
        result = await guard.async_add_specified(artwork, ["sea"], expected_matches=(replace(preview, tag="SEA"),))
        assert (result.status, result.artwork) == ("conflict", None)
    assert _row(state)["specified_tags"] == "First"


@pytest.mark.parametrize("initial,ai,combined,changed", [
    ("First", "Sea", "First,sea", True),
    ("First,sea", "sea", "First,sea", False),
    ("First,Blue,sea", "Blue,sea", "First,sea,Blue", True),
])
async def test_add_or_promote_preserves_metadata_and_retries(
    hass, primary, initial, ai, combined, changed
):
    entry, state = primary
    path = _add_row(state, tags=initial, specified="First", ai=ai)
    before = _row(state)
    version = path.stat()
    with sqlite_connection(state.db_path) as conn:
        conn.executescript(
            "CREATE TABLE updates (ignored INT); CREATE TRIGGER count_updates "
            "AFTER UPDATE OF specified_tags ON local_art "
            "BEGIN INSERT INTO updates VALUES (1); END;"
        )
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        evidence = (await guard.async_find_content(DIGEST, len(CONTENTS))).artwork
        with (
            patch.object(state.exporter, "async_request") as export,
            patch.object(entry.runtime_data.sync, "request_run") as sync,
        ):
            added = await guard.async_add_specified(evidence, [" SEA ", "Sea"])
            assert added.status == "added"
            assert added.artwork.specified_tags == "First,sea"
            assert added.artwork.combined_tags == combined
            old_retry = await guard.async_add_specified(evidence, ["sea"])
            assert old_retry.status == ("conflict" if changed else "already_specified")
            retry = await guard.async_add_specified(added.artwork, ["sea"])
            assert retry.status == "already_specified"
            assert export.call_count == int(not changed)
            sync.assert_not_called()
    assert _row(state) == {**before, "tags": combined, "specified_tags": "First,sea",
                           "revision": before["revision"] + int(changed)}
    assert path.read_bytes() == CONTENTS
    assert path.stat().st_mtime_ns == version.st_mtime_ns
    assert path.stat().st_ino == version.st_ino
    with sqlite_connection(state.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM updates").fetchone() == (1,)


async def test_noop_keeps_legacy_combined_text_and_export_keeps_origins(hass, primary, tmp_path):
    entry, state = primary
    _add_row(state, tags=" First ,first,sea", specified=" First ", ai="sea")
    before = _row(state)
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        evidence = (await guard.async_read_exact(NAME)).artwork
        assert (await guard.async_add_specified(evidence, ["first"])).status == "already_specified"
        assert _row(state) == before
        assert (await guard.async_add_specified(evidence, ["sea"])).status == "added"
    export_dir = tmp_path / "export"
    write_export(state.db_path, export_dir, datetime.now())
    target = tmp_path / "restored.db"
    restore_export(export_dir / "library.json", target, state.library_dir)
    with sqlite_connection(target) as conn:
        assert conn.execute("SELECT specified_tags, ai_tags FROM local_art").fetchone() == (" First ,sea", "sea")


async def test_migrated_row_keeps_legacy_marker_and_ai_history(hass, primary):
    entry, state = primary
    path = Path(state.library_dir) / NAME
    path.write_bytes(CONTENTS)
    # Recreate the pre-split table, then let the normal schema upgrade
    # classify its combined tags as preexisting AI provenance.
    with sqlite_connection(state.db_path) as conn:
        conn.executescript(
            "DROP TABLE local_art; CREATE TABLE local_art (file_path TEXT PRIMARY KEY, "
            "tags TEXT, description TEXT, processed_at TEXT);"
        )
        conn.execute(
            "INSERT INTO local_art VALUES (?, 'current rotation,sea', 'legacy', '2025-01-01T12:00:00')",
            (str(path),),
        )
        library_db.ensure_library_schema(conn)
    before = _row(state)
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        evidence = (await guard.async_read_exact(NAME)).artwork
        result = await guard.async_add_specified(evidence, ["sea"])
        assert result.status == "added"
    assert before["legacy_playlist_marker"] == 1
    assert before["ai_tagged_at"] == "2025-01-01T12:00:00"
    assert _row(state) == {**before, "specified_tags": "sea", "tags": "sea,current rotation",
                           "revision": before["revision"] + 1}


@pytest.mark.parametrize("boundary", ["before-commit", "after-commit"])
async def test_uncertain_readback_only_reconciles_against_current_state(hass, primary, monkeypatch, boundary):
    entry, state = primary
    _add_row(state)
    capability = _cap(hass, entry)
    async with capability.async_guard(external_writers_excluded=True) as guard:
        evidence = (await guard.async_read_exact(NAME)).artwork
        if boundary == "before-commit":
            with sqlite_connection(state.db_path) as conn:
                conn.executescript(
                    "CREATE TRIGGER wrong_tags AFTER UPDATE OF specified_tags ON local_art "
                    "BEGIN UPDATE local_art SET specified_tags='incorrect' WHERE rowid=new.rowid; END;"
                )
            failed = await guard.async_add_specified(evidence, ["new tag"])
            assert _row(state)["specified_tags"] == "First"
        else:
            def _read_failure(*_args):
                raise sqlite3.OperationalError("readback unavailable")

            with monkeypatch.context() as patcher:
                patcher.setattr(verified_artwork, "_find_content", _read_failure)
                failed = await guard.async_add_specified(evidence, ["new tag"])
            assert _row(state)["specified_tags"] == "First,new tag"
            fresh = (await guard.async_find_content(DIGEST, len(CONTENTS))).artwork
            retry = await guard.async_add_specified(fresh, ["new tag"])
            assert retry.status == "already_specified"
            assert retry.artwork.revision == fresh.revision
        assert (failed.status, failed.artwork) == ("unknown", None)


@pytest.mark.parametrize("change", ["replace", "rename", "revision", "epoch", "duplicate", "matches"])
async def test_write_rechecks_prior_evidence(hass, primary, change):
    entry, state = primary
    path = _add_row(state)
    capability = _cap(hass, entry)
    async with capability.async_guard(external_writers_excluded=True) as guard:
        evidence = (await guard.async_read_exact(NAME)).artwork
        matches = await guard.async_combined_tag_matches("new tag")
    if change == "replace":
        replacement = path.with_name("replacement")
        replacement.write_bytes(CONTENTS)
        replacement.replace(path)
    elif change == "rename":
        path.rename(path.with_name("renamed.jpg"))
        with sqlite_connection(state.db_path) as conn:
            conn.execute("UPDATE local_art SET file_path=?", (str(path.with_name("renamed.jpg")),))
    elif change == "duplicate":
        _add_row(state, "copy.jpg")
    elif change == "matches":
        _add_row(state, "other.jpg", contents=b"distinct", tags="new tag", specified="", ai="new tag")
    else:
        with sqlite_connection(state.db_path) as conn:
            if change == "epoch":
                library_db.rotate_epoch(conn)
            else:
                conn.execute("UPDATE local_art SET sha256='refreshed hash'")
    async with capability.async_guard(external_writers_excluded=True) as guard:
        after = await guard.async_add_specified(evidence, ["new tag"], expected_matches=(matches,))
        assert (after.status, after.artwork) == ("conflict", None)
    with sqlite_connection(state.db_path) as conn:
        assert not conn.execute("SELECT 1 FROM local_art WHERE specified_tags LIKE '%new tag%'").fetchall()


async def test_invalid_submission_is_atomic(hass, primary):
    entry, state = primary
    _add_row(state)
    before = _row(state)
    async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
        evidence = (await guard.async_read_exact(NAME)).artwork
        for tags in ([], ["safe", "two,tags"], ["a" * 81], ["valid"] * 51, ["\ud800"], ["safe", 1], "single"):
            assert (await guard.async_add_specified(evidence, tags)).status == "conflict"
        assert (await guard.async_add_specified(replace(evidence, sha256="bad"), ["valid"])).status == "conflict"
    assert _row(state) == before


async def test_concurrent_revision_neutral_writer_merges_latest_provenance(hass, primary):
    entry, state = primary
    _add_row(state, tags="First,sea", ai="sea")
    capability = _cap(hass, entry)
    async with capability.async_guard(external_writers_excluded=True) as guard:
        expected = (await guard.async_read_exact(NAME)).artwork

    async def _add(tags):
        async with capability.async_guard(external_writers_excluded=True) as guard:
            return await guard.async_add_specified(expected, tags)

    results = await asyncio.gather(_add(["sea"]), _add(["sky"]))
    assert [result.status for result in results] == ["added", "added"]
    assert _row(state)["specified_tags"] == "First,sea,sky"


async def test_cancellation_requested_before_dispatch_leaves_row_untouched(hass, primary):
    entry, state = primary
    _add_row(state)

    async def _write():
        async with _cap(hass, entry).async_guard(external_writers_excluded=True) as guard:
            expected = (await guard.async_read_exact(NAME)).artwork
            asyncio.current_task().cancel()
            return await guard.async_add_specified(expected, ["new tag"])

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(_write())
    assert _row(state)["specified_tags"] == "First"


async def test_cancelled_add_keeps_guard_and_unload_waits_for_writer(hass, primary, monkeypatch):
    entry, state = primary
    _add_row(state)
    cap = _cap(hass, entry)
    started = asyncio.Event()
    release = threading.Event()
    original = verified_artwork._add_specified

    def _paused(*args):
        hass.loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return original(*args)

    monkeypatch.setattr(verified_artwork, "_add_specified", _paused)

    async def _write():
        async with cap.async_guard(external_writers_excluded=True) as guard:
            expected = (await guard.async_read_exact(NAME)).artwork
            return await guard.async_add_specified(expected, ["new tag"])

    writer = asyncio.create_task(_write())
    await asyncio.wait_for(started.wait(), 5)
    try:
        writer.cancel()
        await asyncio.sleep(0)
        writer.cancel()
        waiting_writer = asyncio.create_task(_write())
        await asyncio.sleep(0)
        waiting_writer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting_writer
        unload = asyncio.create_task(hass.config_entries.async_unload(entry.entry_id))
        await asyncio.sleep(0)
        assert not unload.done()
        assert not writer.done()
        assert _row(state)["specified_tags"] == "First"
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await writer
    assert await unload
    assert _row(state)["specified_tags"] == "First,new tag"
    assert verified_artwork.get_verified_artwork(hass, entry.entry_id) is None
    async with cap.async_guard(external_writers_excluded=True) as guard:
        assert (await guard.async_read_exact(NAME)).status == "unknown"


@pytest.mark.parametrize("case", ["promotion", "cancelled-promotion", "noop", "preclaim"])
async def test_sync_submission_failure_preserves_committed_promotion_export(hass, primary, monkeypatch, case):
    entry, state = primary
    specified = "first,sea" if case == "noop" else "first"
    _add_row(state, tags="first,sea", specified=specified, ai="sea")
    original_row = _row(state)
    capability = _cap(hass, entry)
    lock = curator_lock(hass)
    claimed = threading.Event()
    release = threading.Event()
    submitted = asyncio.Event()
    error = RuntimeError("executor submission fault")
    original_add = verified_artwork._add_specified
    original_submit = hass.async_add_executor_job
    export_observations = []
    expected_exports = (
        [(hass.loop, True, {**original_row, "specified_tags": "first,sea"})]
        if case in {"promotion", "cancelled-promotion"} else []
    )

    def paused_add(*args):
        claimed.set()
        assert release.wait(5)
        return original_add(*args)

    def request_export():
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        export_observations.append((loop, lock.locked(), _row(state)))

    async def write():
        async with capability.async_guard(external_writers_excluded=True) as guard:
            artwork = (await guard.async_read_exact(NAME)).artwork
            return await guard.async_add_specified(artwork, ["sea"])

    monkeypatch.setattr(verified_artwork, "_add_specified", paused_add)
    with ThreadPoolExecutor(max_workers=1) as executor:
        if case == "preclaim":
            executor.submit(release.wait, 5)
        queued = None

        def fail_submission(function, *args):
            nonlocal queued
            if getattr(function, "__wrapped__", None) is not paused_add:
                return original_submit(function, *args)
            queued = executor.submit(function, *args)
            if case != "preclaim":
                assert claimed.wait(5)
            submitted.set()
            raise error

        monkeypatch.setattr(hass, "async_add_executor_job", fail_submission)
        with (
            patch.object(state.exporter, "async_request", side_effect=request_export) as export,
            patch.object(entry.runtime_data.sync, "request_run") as sync,
        ):
            waiting = asyncio.create_task(write())
            try:
                await asyncio.wait_for(submitted.wait(), 5)
                if case != "preclaim":
                    if case == "cancelled-promotion":
                        waiting.cancel("first")
                        await asyncio.sleep(0)
                        waiting.cancel("second")
                        await asyncio.sleep(0)
                    assert lock.locked()
                    assert not waiting.done()
                    export.assert_not_called()
                    release.set()
                if case == "cancelled-promotion":
                    with pytest.raises(asyncio.CancelledError, match="second"):
                        await waiting
                else:
                    with pytest.raises(RuntimeError) as caught:
                        await waiting
                    assert caught.value is error
                assert export_observations == expected_exports
                assert export.call_count == len(expected_exports)
                sync.assert_not_called()
            finally:
                release.set()
                await asyncio.gather(waiting, return_exceptions=True)
                if queued is not None:
                    await asyncio.wrap_future(queued)
            assert export_observations == expected_exports
            assert export.call_count == len(expected_exports)
    assert claimed.is_set() is (case != "preclaim")
    assert _row(state) == {**original_row, "specified_tags": "first" if case == "preclaim" else "first,sea"}


@pytest.mark.parametrize("action", ["process_inbox", "sync_library", "tag_untagged"])
@pytest.mark.parametrize("change", ["retire", "replace"])
async def test_queued_curator_rechecks_original_primary(hass, primary, monkeypatch, action, change):
    entry, _ = primary
    runtime = entry.runtime_data
    curator = ContentCurator(hass, entry, SimpleNamespace())
    reached_body = False

    async def _body(*_args):
        nonlocal reached_body
        reached_body = True
        return {"error": "old operation ran"}

    def _analyzer():
        nonlocal reached_body
        reached_body = True
        return None, "", "old operation ran"

    if action == "tag_untagged":
        monkeypatch.setattr(curator, "_build_analyzer", _analyzer)
    else:
        monkeypatch.setattr(curator, f"_async_{action}_locked", _body)

    async with curator_lock(hass):
        task = asyncio.create_task(getattr(curator, f"async_{action}")())
        await asyncio.sleep(0)
        assert not task.done()
        if change == "retire":
            runtime.retiring = True
        else:
            entry.runtime_data = replace(runtime)
            hass.data[DOMAIN][LIBRARY_RUNTIME_KEY] = entry.runtime_data
    try:
        assert (await task)["error"]
        assert not reached_body
    finally:
        runtime.retiring = False
        entry.runtime_data = runtime
        hass.data[DOMAIN][LIBRARY_RUNTIME_KEY] = runtime


async def test_executor_future_cancellation_cannot_release_running_writer(hass, primary, monkeypatch):
    entry, state = primary
    _add_row(state)
    capability = _cap(hass, entry)
    original = verified_artwork._add_specified
    submit = hass.async_add_executor_job
    started = asyncio.Event()
    release = threading.Event()
    jobs = []

    def _paused(*args):
        hass.loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return original(*args)

    def _capture(*args):
        job = submit(*args)
        jobs.append(job)
        return job

    monkeypatch.setattr(verified_artwork, "_add_specified", _paused)

    async def _write():
        async with capability.async_guard(external_writers_excluded=True) as guard:
            artwork = (await guard.async_read_exact(NAME)).artwork
            with monkeypatch.context() as patcher:
                patcher.setattr(hass, "async_add_executor_job", _capture)
                return await guard.async_add_specified(artwork, ["new tag"])

    writer = asyncio.create_task(_write())
    await asyncio.wait_for(started.wait(), 5)
    entered = asyncio.Event()

    async def _next():
        async with capability.async_guard():
            entered.set()

    try:
        assert jobs[0].cancel()
        successor = asyncio.create_task(_next())
        for _ in range(8):
            await asyncio.sleep(0)
        assert not entered.is_set()
        assert not writer.done()
    finally:
        release.set()
        outcome = await asyncio.gather(writer, successor, return_exceptions=True)
    assert outcome[0].status == "added"
    assert _row(state)["specified_tags"] == "First,new tag"


async def test_executor_future_cancellation_disarms_a_queued_writer(hass, primary, monkeypatch):
    entry, state = primary
    _add_row(state)
    capability = _cap(hass, entry)
    original = verified_artwork._add_specified
    attempted = threading.Event()
    release = threading.Event()
    submitted = asyncio.Event()
    jobs = []

    def _observe(*args):
        attempted.set()
        return original(*args)

    monkeypatch.setattr(verified_artwork, "_add_specified", _observe)
    with ThreadPoolExecutor(max_workers=1) as executor:
        blocker = hass.loop.run_in_executor(executor, release.wait, 5)

        def _queue(function, *args):
            queued = hass.loop.run_in_executor(executor, function, *args)
            exposed = asyncio.shield(queued)
            jobs.extend([queued, exposed])
            submitted.set()
            return exposed

        async def _write():
            async with capability.async_guard(external_writers_excluded=True) as guard:
                artwork = (await guard.async_read_exact(NAME)).artwork
                with monkeypatch.context() as patcher:
                    patcher.setattr(hass, "async_add_executor_job", _queue)
                    return await guard.async_add_specified(artwork, ["new tag"])

        writer = asyncio.create_task(_write())
        try:
            await asyncio.wait_for(submitted.wait(), 5)
            assert jobs[1].cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(writer, 5)
            assert not curator_lock(hass).locked()
        finally:
            release.set()
            await blocker
            if jobs:
                await jobs[0]
    assert not attempted.is_set()
    assert _row(state)["specified_tags"] == "First"


async def test_guard_scope_cannot_escape_and_runtime_reload_invalidates_evidence(hass, primary):
    entry, state = primary
    _add_row(state)
    capability = _cap(hass, entry)
    async with capability.async_guard(external_writers_excluded=True) as guard:
        evidence = (await guard.async_read_exact(NAME)).artwork
        other_task = asyncio.create_task(guard.async_read_exact(NAME))
        assert (await other_task).status == "unknown"
    assert (await guard.async_read_exact(NAME)).status == "unknown"
    with patch("custom_components.frame_curator.library_runtime.CACHE_DIR", Path(state.library_dir).parent / "cache"):
        assert await hass.config_entries.async_reload(entry.entry_id)
    replacement = _cap(hass, entry)
    assert replacement is not capability
    async with replacement.async_guard(external_writers_excluded=True) as guard:
        assert (await guard.async_add_specified(evidence, ["new tag"])).status == "conflict"
    assert _row(state)["specified_tags"] == "First"


async def test_live_restore_keeps_guard_after_service_cancellation(hass, primary, tmp_path, monkeypatch):
    entry, state = primary
    _add_row(state)
    source = write_export(state.db_path, tmp_path / "restore", datetime.now())
    cap = _cap(hass, entry)
    async with cap.async_guard(external_writers_excluded=True) as guard:
        old = (await guard.async_read_exact(NAME)).artwork

    started = asyncio.Event()
    release = threading.Event()

    def _paused_restore(*args):
        hass.loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return restore_export(*args)

    monkeypatch.setattr("custom_components.frame_curator.export.restore_export", _paused_restore)
    restore = asyncio.create_task(hass.services.async_call(
        DOMAIN, "library_restore", {"source": str(source), "replace_live": True},
        blocking=True, return_response=True,
    ))
    await asyncio.wait_for(started.wait(), 5)
    try:
        restore.cancel()
        await asyncio.sleep(0)
        assert curator_lock(hass).locked()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await restore
    async with cap.async_guard(external_writers_excluded=True) as guard:
        after = (await guard.async_read_exact(NAME)).artwork
        assert after.epoch != old.epoch
        assert (await guard.async_add_specified(old, ["new tag"])).status == "conflict"


@pytest.mark.parametrize("location,name", [
    ("library", NAME), ("inbox", NAME), ("inbox", f"{NAME}.tags.json"), ("outside", "check.db"),
])
async def test_restore_check_guards_media_targets(hass, primary, tmp_path, monkeypatch, location, name):
    _, state = primary
    _add_row(state)
    root = {"library": Path(state.library_dir), "inbox": Path(state.inbox_dir), "outside": tmp_path}[location]
    path = root / name
    source = write_export(state.db_path, tmp_path / "restore", datetime.now())
    resolved = asyncio.Event()
    from custom_components import frame_curator

    resolve = frame_curator.ensure_allowed_local_path

    def _observe_target(hass, candidate):
        result = resolve(hass, candidate)
        if result == path:
            resolved.set()
        return result

    monkeypatch.setattr(frame_curator, "ensure_allowed_local_path", _observe_target)
    with patch.object(hass, "async_add_executor_job", wraps=hass.async_add_executor_job) as submit:
        async with curator_lock(hass):
            task = asyncio.create_task(hass.services.async_call(
                DOMAIN, "library_restore", {"source": str(source), "check_db": str(path)},
                blocking=True, return_response=True,
            ))
            await asyncio.wait_for(resolved.wait(), 5)
            dispatched = any(
                getattr(call.args[0], "__wrapped__", call.args[0]) is restore_export for call in submit.call_args_list
            )
        assert (await task)["rows"] == 1
    assert dispatched is (location == "outside")
