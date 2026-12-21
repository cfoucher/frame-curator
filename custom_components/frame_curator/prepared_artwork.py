"""Opt-in preparation of registered artwork identities for trusted in-process callers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import stat
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import uuid4

from . import verified_artwork as va
from .library_guard import curator_lock
from .primary_writer import WriterReadBusy
from .rules import normalize_tag

if TYPE_CHECKING:
    import os
    import sqlite3
    from collections.abc import AsyncIterator, Iterator

_MAX_COUNTER = (1 << 63) - 1
_MAX_SLICES = 16
_PREPARE_SECONDS = 30
_READ_SECONDS = 4
_DIGEST_SLOT = 33  # A presence byte and the raw SHA-256 digest.

type PreparationStatus = Literal["pending", "ready", "busy", "unknown"]
type GalleryMember = tuple[str, int, str, int]  # name, row revision, SHA-256, byte size


class _DeadlineExpired(Exception):
    """The work window expired without a loss of inventory or lease trust."""


class PreparedArtworkAuthority(Protocol):
    """Authority for the exact Primary and every writer, including the curator.

    Establish trusted mount and writer coverage before use. Advance a monotonic,
    non-reusable generation before any potential mutation, even on rollback, and
    across every trust discontinuity, even if the same mount returns. Cover the
    files, registered rows and provenance, DB or mount replacement, reload and
    restore. Exclude writers until the lease releases. All methods run on the HA
    loop and must be nonblocking. No authority comes from this module.
    """

    def try_read(self) -> PreparedArtworkLease | None:
        """Acquire shared exclusion immediately, or return None without a lease."""


class PreparedArtworkLease(Protocol):
    """An acquired exclusion lease; valid only until release."""

    def generation(self) -> int | None:
        """Return a positive 63-bit generation while trust and exclusion hold."""

    def release(self) -> None:
        """Release exclusion after all submitted work settles."""


@dataclass(slots=True)
class _Stage:
    sizes: frozenset[int]
    deadline: float
    slots: bytearray
    generation: int | None = None
    slices: int = 0
    cursor: int = 0
    roster: bytes | None = None


@dataclass(frozen=True, slots=True)
class _View:
    sizes: frozenset[int]
    slots: bytearray
    roster: bytes


class PreparedArtwork:
    """One staged demand and one published view. Use only on the HA loop."""

    def __init__(self, capability: va.VerifiedArtwork, authority: PreparedArtworkAuthority | None):
        self._cap = capability
        self._authority = authority
        self._gallery_scope = uuid4().hex
        self._generation = -1 if authority is None else 0
        self._revoked = False
        self._demand = 0
        self._running = False
        self._stage: _Stage | None = None
        self._view: _View | None = None

    def _invalidate(self) -> None:
        self._revoked = True
        self._stage = self._view = None

    def _current(self) -> bool:
        return self._cap._prepared is self and self._cap._current()

    def covers(self, capability: va.VerifiedArtwork | None) -> bool:
        """Return whether this preparation belongs to the current Primary capability."""
        return capability is self._cap and self._current()

    def _same_generation(self, lease: PreparedArtworkLease, expected: int) -> bool:
        try:
            generation = lease.generation()
            if self._current() and not self._revoked and type(generation) is int and generation == expected:
                return True
            if type(generation) is int and self._generation < generation <= _MAX_COUNTER:
                self._generation = generation
        except Exception:
            pass
        self._invalidate()
        return False

    def _admit(self, lease: PreparedArtworkLease) -> int | None:
        try:
            generation = lease.generation()
        except Exception:
            generation = None
        minimum = 0 if self._authority is None else 1
        if (
            not self._current() or type(generation) is not int or not minimum <= generation <= _MAX_COUNTER
            or generation < self._generation or (generation == self._generation and self._revoked)
        ):
            self._invalidate()
            return None
        if generation > self._generation:
            self._view = None
            if self._stage is not None and self._stage.generation is not None:
                self._stage = None
            self._generation = generation
            self._revoked = False
        return generation

    @contextmanager
    def _lease(self) -> Iterator[tuple[PreparedArtworkLease, int] | None]:
        try:
            lease = self._authority.try_read() if self._authority is not None and self._current() else None
        except Exception:
            lease = None
        if lease is None:
            self._invalidate()
            yield None
            return
        generation = None
        try:
            generation = self._admit(lease)
            yield None if generation is None else (lease, generation)
        finally:
            try:
                if generation is not None:
                    self._same_generation(lease, generation)
            finally:
                try:
                    lease.release()
                except Exception as err:
                    self._invalidate()
                    raise va._Incomplete("Prepared read exclusion could not release cleanly") from err

    @asynccontextmanager
    async def _async_admission(self):
        if self._authority is None:
            async with self._cap._async_enrolled_read() as guard:
                lease = guard._lease
                generation = self._admit(lease)
                try:
                    yield None if generation is None else (guard, lease, generation)
                finally:
                    if generation is not None:
                        self._same_generation(lease, generation)
            return
        with self._lease() as admission:
            if admission is None:
                yield None
                return
            async with self._cap._async_try_guard() as guard:
                if guard is None:
                    raise WriterReadBusy("Primary curator guard is busy")
                yield guard, *admission

    async def async_prepare_slice(self, demand: int, sizes: tuple[int, ...]) -> PreparationStatus:
        """Run at most one warmup slice. Reuse the same ID and sizes for retries.

        Demand IDs are strictly increasing positive 63-bit integers. Supply a
        new ID only for a new demand. Retry ``pending`` or ``busy`` with backoff.
        ``unknown`` ends an admitted demand. Nothing schedules work internally.
        """
        if type(demand) is not int or not 0 < demand <= _MAX_COUNTER or demand < self._demand:
            return "unknown"
        requested_sizes = (
            frozenset(sizes)
            if type(sizes) is tuple and 1 <= len(sizes) <= va._MAX_LOOKUP_IDENTITIES and all(map(va._valid_size, sizes))
            else frozenset()
        )
        retry = demand == self._demand
        if (
            not requested_sizes or len(requested_sizes) != len(sizes)
            or (retry and self._stage is not None and self._stage.sizes != requested_sizes)
        ):
            if retry:
                self._stage = None
            return "unknown"
        if self._running:
            return "busy"
        if self._stage is not None and monotonic() >= self._stage.deadline:
            self._stage = None
        if not retry:
            if self._stage is not None:
                return "busy"
            self._demand = demand
            self._stage = _Stage(
                requested_sizes, monotonic() + _PREPARE_SECONDS, bytearray(_DIGEST_SLOT * va._MAX_ROWS),
            )
        stage = self._stage
        if stage is None:
            return "unknown"
        if (task := asyncio.current_task()) is not None and task.cancelling():
            self._stage = None
            raise asyncio.CancelledError
        # Avoid consulting the external authority when a curator writer is ahead.
        if not curator_lock(self._cap._hass).available():
            return "busy"

        self._running = True
        try:
            async with self._async_admission() as admission:
                if admission is None or self._stage is not stage:
                    return "unknown"
                guard, lease, generation = admission
                if not self._same_generation(lease, generation):
                    return "unknown"
                stage.generation = generation
                stage.slices += 1  # Charge before submitting, even if the executor never starts.
                result = await guard._async_read(_prepare_slice, None, stage)
                if result is None or not self._same_generation(lease, generation):
                    self._invalidate()
                    return "unknown"
                if self._stage is not stage:
                    return "unknown"
                if monotonic() >= stage.deadline:
                    self._stage = None
                    return "unknown"
                stage.roster, stage.cursor, complete = result
                if complete:
                    self._view = _View(stage.sizes, stage.slots, stage.roster)
                    self._stage = None
                elif stage.slices >= _MAX_SLICES:
                    self._stage = None
            if self._revoked:
                return "unknown"
            if complete:
                return "ready"
            return "pending" if self._stage is stage else "unknown"
        except WriterReadBusy:
            return "busy"
        except _DeadlineExpired:
            self._stage = None
            return "unknown"
        except asyncio.CancelledError:
            # The guard waits for the executor to stop before the lease releases.
            self._stage = None
            raise
        except Exception:
            self._invalidate()
            return "unknown"
        finally:
            self._running = False

    @asynccontextmanager
    async def async_read_guard(self) -> AsyncIterator[GuardedPreparedArtwork | None]:
        """Yield a prepared-only guard, or None. Hold exclusion through its use.

        Make the final decision and reply inside this scope. Call ``still_trusted``
        immediately before the reply, with no intervening await. Cold and busy
        reads neither wait for warmup nor fall back to live artwork hashing.
        """
        deadline = monotonic() + _READ_SECONDS
        if curator_lock(self._cap._hass).available():
            async with AsyncExitStack() as stack:
                try:
                    admission = await stack.enter_async_context(self._async_admission())
                except WriterReadBusy:
                    admission = None
                except Exception:
                    self._invalidate()
                    admission = None
                if admission is not None and self._view is not None:
                    scope = GuardedPreparedArtwork(self, *admission, deadline)
                    if scope.still_trusted():
                        yield scope
                        return
        yield None


class GuardedPreparedArtwork:
    """A prepared-only lookup scope owned by the acquiring task."""

    def __init__(
        self, prepared: PreparedArtwork, guard: va.GuardedArtwork,
        lease: PreparedArtworkLease, generation: int, deadline: float,
    ):
        self._prepared = prepared
        self._guard = guard
        self._lease = lease
        self._generation = generation
        self._deadline = deadline
        self._evidence_scope = object()

    def still_trusted(self) -> bool:
        """Recheck authoritativeness and the scope's deadline immediately before use."""
        prepared = self._prepared
        if not self._guard._owned():
            return False
        return (
            prepared._same_generation(self._lease, self._generation)
            and prepared._view is not None
            and monotonic() < self._deadline
        )

    def mutation_generation(self) -> va._MutationGeneration | None:
        """Return the enrolled publication generation while the prepared scope is valid."""
        writer = self._prepared._cap._writer
        if writer is not None and self.still_trusted():
            return writer.storage.enrollment, self._generation
        return None

    def trusted_generation(self) -> int | None:
        """Return the current counter for evidence consumed inside this scope."""
        return self._generation if self.still_trusted() else None

    async def async_combined_tag_matches(self, tag: str) -> va.TagMatches:
        """Read current combined-tag membership without reading artwork bytes."""
        if self.still_trusted():
            result = await self._guard.async_combined_tag_matches(tag)
            if result.status == "complete" and self.still_trusted():
                return replace(result, _prepared_scope=self._evidence_scope)
        return va.TagMatches("unknown")

    def gallery_binding(
        self, entry_id: str, matches: va.TagMatches, artworks: tuple[va.ArtworkEvidence, ...],
    ) -> str | None:
        """Bind an approved nonempty match set. Use only evidence from this scope.

        The caller approves ``artworks`` and makes its final trust check before
        publishing the binding. Pass it as ``gallery.exact.binding`` in the
        card action, alongside the exact frame entry ID and canonical tag.
        """
        if (
            matches.status != "complete" or matches._prepared_scope is not self._evidence_scope
            or len(artworks) != len(matches.matches)
            or any(art._prepared_scope is not self._evidence_scope or art.epoch != matches.epoch for art in artworks)
            or {art.name for art in artworks} != {match.name for match in matches.matches}
        ):
            return None
        members = tuple((art.name, art.revision, art.sha256, art.size) for art in artworks)
        return self._binding_for_members(entry_id, matches.tag, matches.epoch, members)

    def _binding_for_members(
        self, entry_id: str, tag: str | None, epoch: str | None, members: tuple[GalleryMember, ...],
    ) -> str | None:
        if (
            not entry_id or not va._bounded_tag_text(tag) or tag != normalize_tag(tag)
            or not epoch or not 0 < len(members) <= va._MAX_LOOKUP_IDENTITIES
            or any(
                not va._safe_name(name) or type(revision) is not int or revision < 0 or not va._valid_content(digest, size)
                for name, revision, digest, size in members
            )
            or not self.still_trusted()
        ):
            return None
        payload = (self._prepared._gallery_scope, self._generation, entry_id, tag, epoch, sorted(members))
        return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()

    async def async_lookup_many(self, identities: tuple[va._Identity, ...]) -> dict[va._Identity, va.IdentityRead] | None:
        """Read current row evidence using prepared digests, or return no evidence."""
        if not self.still_trusted() or not va._valid_identities(identities):
            return None
        prepared = self._prepared
        view = prepared._view
        if view is None or any(size not in view.sizes for _, size in identities):
            return None
        if not identities:
            return {}
        try:
            result = await self._guard._async_read(_find_prepared, None, self._deadline, view, identities)
        except _DeadlineExpired:
            prepared._same_generation(self._lease, self._generation)
            return None
        except Exception:
            result = None
        if result is None:
            prepared._invalidate()
            return None
        if not self.still_trusted():
            return None
        return {
            key: replace(read, artwork=replace(read.artwork, _prepared_scope=self._evidence_scope))
            if read.artwork is not None else read
            for key, read in result.items()
        }


class _PreparedRows:
    """Fingerprint every registered row and file version in rowid order."""

    def __init__(self, epoch: str, inventory: va._Inventory, db_identity: tuple[int, int], slots: bytearray):
        self._slots = slots
        self._roster = hashlib.sha256()
        self._roster.update(repr((epoch, str(inventory.root), va._file_version(inventory.version), db_identity)).encode())

    def record(self, row: sqlite3.Row, name: str, version: os.stat_result) -> None:
        if type(row["revision"]) is not int:
            raise va._Incomplete("Registered row has no usable revision")
        # The canonical path is fixed by the validated root and name. Distinguish
        # the legacy unnamed row from a named row for the same file.
        self._roster.update(repr((row["rowid"], row["name"], name, row["revision"], va._file_version(version))).encode())

    def fingerprint(self) -> bytes:
        return self._roster.digest()

    def digest(self, index: int) -> str:
        offset = index * _DIGEST_SLOT
        if self._slots[offset] != 1:
            raise va._Incomplete("Prepared digest is missing")
        return self._slots[offset + 1:offset + _DIGEST_SLOT].hex()


def _db_identity(path: Path) -> tuple[int, int]:
    version = path.lstat()
    if not stat.S_ISREG(version.st_mode):
        raise va._Incomplete("Primary database is not a regular file")
    return version.st_dev, version.st_ino


@contextmanager
def _prepared_inputs(
    cap: va.VerifiedArtwork, deadline: float, slots: bytearray, read_only: bool,
) -> Iterator[tuple[sqlite3.Connection, va._Inventory, str, _PreparedRows]]:
    def _check_deadline() -> None:
        if monotonic() >= deadline:
            raise _DeadlineExpired

    _check_deadline()
    path = Path(cap._primary.db_path)
    db_identity = _db_identity(path)
    with va._locked_db(cap, timeout=0, read_only=read_only) as conn, va._inventory(cap, check=_check_deadline) as inventory:
        epoch = va._epoch(conn)
        rows = _PreparedRows(epoch, inventory, db_identity, slots)
        yield conn, inventory, epoch, rows
    if _db_identity(path) != db_identity:
        raise va._Incomplete("Primary database changed during the scan")
    _check_deadline()


def _prepare_slice(cap: va.VerifiedArtwork, stage: _Stage, read_only: bool = False) -> tuple[bytes, int, bool]:
    with _prepared_inputs(cap, stage.deadline, stage.slots, read_only) as (conn, inventory, _, rows):
        scanned = []
        for row in va._rows(conn, va._IDENTITY_FIELDS):
            name = va._file_name(inventory, row)
            version = inventory.stat(name)
            rows.record(row, name, version)
            scanned.append((name, version))
        roster = rows.fingerprint()
        if stage.roster is not None and roster != stage.roster:
            raise va._Incomplete("Registered inventory changed since preparation began")
        cursor = stage.cursor
        while cursor < len(scanned):
            name, version = scanned[cursor]
            if version.st_size in stage.sizes:
                if inventory.hash_bytes + version.st_size > va._MAX_HASH_BYTES:
                    break
                digest = inventory.digest(name, version)
                offset = cursor * _DIGEST_SLOT
                stage.slots[offset:offset + _DIGEST_SLOT] = b"\1" + bytes.fromhex(digest)
            cursor += 1
        for name, version in scanned:
            if va._file_version(inventory.stat(name)) != va._file_version(version):
                raise va._Incomplete("Registered file changed during preparation")
        if cursor == stage.cursor and cursor < len(scanned):
            raise va._Incomplete("Prepared slice could not make progress")
        return roster, cursor, cursor == len(scanned)


def _find_prepared(
    cap: va.VerifiedArtwork, deadline: float, view: _View, identities: tuple[va._Identity, ...],
    read_only: bool = False,
) -> dict[va._Identity, va.IdentityRead]:
    with _prepared_inputs(cap, deadline, view.slots, read_only) as (conn, inventory, epoch, rows):
        result = va._lookup_many(cap, conn, epoch, inventory, identities, prepared=rows)
        if rows.fingerprint() != view.roster:
            raise va._Incomplete("Registered inventory changed after preparation")
        return result
