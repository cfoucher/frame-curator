"""Bounded identity and specified-tag operations for trusted in-process callers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import library_db
from .ai import DEFAULT_MAX_IMAGE_BYTES, normalize_analysis_tags
from .const import CONF_ROLE, KIND_LIBRARY, ROLE_PRIMARY
from .database import sqlite_connection
from .file_access import (
    ensure_allowed_local_path,
    is_library_image,
    open_regular_local_file,
    same_file_version,
)
from .library_guard import async_run_library_job, async_wait_for_library_job, curator_lock, submit_library_job
from .primary_writer import WriterUncertain, enrolled_writes_required, refuse_uncovered_write
from .roles import entry_kind, library_runtime
from .rules import known_tags, normalize_tag
from .tag_files import MAX_TAG_FILE_BYTES, MAX_TAG_FILE_ENTRIES

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

    from .library_runtime import LibraryRuntime, PrimaryState
    from .prepared_artwork import PreparedArtwork, PreparedArtworkAuthority, _PreparedRows
    from .primary_writer import _ReadLease

SIGNAL_VERIFIED_ARTWORK_EXPORT_REQUIRED = "frame_curator_verified_artwork_export_required"
_MAX_ROWS = 10_000
_MAX_DIRECTORY_ENTRIES = 20_000
_MAX_LOOKUP_IDENTITIES = 512
_MAX_HASH_BYTES = 128 * 1024 * 1024
_MAX_ROW_BYTES = 1024 * 1024
_MAX_IDENTITY_EVIDENCE_BYTES = 32 * 1024 * 1024
_MAX_TAG_SCAN_BYTES = 32 * 1024 * 1024
_HASH_CHUNK = 1024 * 1024
_SHA256 = re.compile(r"[a-f0-9]{64}")

type _Identity = tuple[str, int]
type _MutationGeneration = tuple[str, int]


class _Incomplete(OSError):
    """The available evidence does not cover the requested decision."""


@dataclass(frozen=True, slots=True)
class TagMatch:
    """An exact Primary name and the stored combined and source text."""

    name: str
    combined_tags: str | None
    specified_tags: str
    ai_tags: str


@dataclass(frozen=True, slots=True)
class _RowVersion:
    generation: object
    rowid: int
    path: str
    root: tuple[int, int]
    file: tuple[int, int, int, int, int]


@dataclass(frozen=True, slots=True)
class ArtworkEvidence(TagMatch):
    """A current exact row and file. Keep the version opaque and in process."""

    epoch: str
    revision: int
    sha256: str
    size: int
    _version: _RowVersion = field(repr=False)
    _mutation: _MutationGeneration | None = field(default=None, repr=False)
    _prepared_scope: object | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class IdentityRead:
    """Coverage applies to registered rows, not inbox or unregistered files."""

    status: Literal["unique", "absent", "ambiguous", "unknown"]
    artwork: ArtworkEvidence | None = None
    rows_examined: int | None = None


@dataclass(frozen=True, slots=True)
class TagMatches:
    """An exact normalized combined-tag query, including both stored origins."""

    status: Literal["complete", "unknown"]
    tag: str | None = None
    epoch: str | None = None
    matches: tuple[TagMatch, ...] = ()
    rows_examined: int | None = None
    _generation: object | None = field(default=None, repr=False)
    _mutation: _MutationGeneration | None = field(default=None, repr=False)
    _prepared_scope: object | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class AddResult:
    """Only success includes fresh evidence after the commit boundary."""

    status: Literal["added", "already_specified", "conflict", "unknown"]
    artwork: ArtworkEvidence | None = None


@dataclass(frozen=True, slots=True)
class _AddOutcome:
    result: AddResult
    export: bool = False
    safe_to_release: bool = True


def get_verified_artwork(hass: HomeAssistant, entry_id: str) -> VerifiedArtwork | None:
    """Resolve the supported capability for an explicit loaded Primary Library ID."""
    runtime = library_runtime(hass)
    capability = getattr(runtime, "verified_artwork", None)
    if isinstance(capability, VerifiedArtwork) and capability.entry_id == entry_id and capability._current():
        return capability
    return None


class VerifiedArtwork:
    """Owned by one loaded runtime. Enrolled reads and writes use separate scopes."""

    api_version = 1

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, runtime: LibraryRuntime, primary: PrimaryState):
        self._hass = hass
        self._entry = entry
        self._runtime = runtime
        self._primary = primary
        self._writer = primary.writer
        self._generation = object()
        self._owner: asyncio.Task | None = None
        self._issued_guard: GuardedArtwork | None = None
        self._prepared: PreparedArtwork | None = None

    @property
    def entry_id(self) -> str:
        return self._entry.entry_id

    def enable_prepared_artwork(self, authority: PreparedArtworkAuthority | None = None) -> PreparedArtwork:
        """Opt in on the HA loop. Only legacy mode accepts a caller's authority."""
        from .prepared_artwork import PreparedArtwork

        if enrolled_writes_required(self._hass) and (authority is not None or self._writer is None):
            refuse_uncovered_write(self._hass, "Caller-supplied prepared artwork authority")
        if not self._current():
            if self._writer is not None:
                self._writer.require_verified_coverage()
            raise RuntimeError("Prepared artwork requires a loaded Primary")
        if self._writer is None and not callable(getattr(authority, "try_read", None)):
            raise TypeError("Prepared artwork requires a writer exclusion authority")
        if self._prepared is None:
            self._prepared = PreparedArtwork(self, authority)
        elif self._prepared._authority is not authority:
            raise RuntimeError("Prepared artwork already has a writer authority")
        return self._prepared

    def _current(self) -> bool:
        # A settings update can schedule reload without changing entry state yet.
        from .library_runtime import primary_paths

        entry = self._entry
        if self._writer is not None:
            try:
                self._writer.require_verified_coverage()
            except ServiceValidationError:
                return False
        elif enrolled_writes_required(self._hass):
            return False
        return (
            not self._runtime.retiring
            and self._hass.config_entries.async_get_entry(self.entry_id) is entry
            and entry.state is ConfigEntryState.LOADED
            and entry_kind(entry) == KIND_LIBRARY
            and entry.data.get(CONF_ROLE) == ROLE_PRIMARY
            and getattr(entry, "runtime_data", None) is self._runtime
            and library_runtime(self._hass) is self._runtime
            and self._runtime.role == ROLE_PRIMARY
            and self._runtime.primary is self._primary
            and primary_paths(entry.options)[:2] == (self._primary.library_dir, self._primary.inbox_dir)
        )

    @asynccontextmanager
    async def async_read_guard(self):
        """Yield an enrolled read scope or None. Use its final check before a reply."""
        async with AsyncExitStack() as stack:
            try:
                guard = await stack.enter_async_context(self._async_enrolled_read())
            except (OSError, RuntimeError, ServiceValidationError):
                guard = None
            yield guard

    @asynccontextmanager
    async def _async_enrolled_read(self):
        if self._writer is None or not self._current():
            raise ServiceValidationError("Current Primary writer coverage is required")
        async with self._writer.async_read() as lease:
            with self._guarded(True, lease) as guard:
                yield guard

    async def async_add_specified(
        self, expected: ArtworkEvidence, tags: list[str] | tuple[str, ...], *,
        expected_matches: tuple[TagMatches, ...] = (),
    ) -> AddResult:
        """Commit an approved addition after the read scope ends; never upgrade it."""
        if (task := asyncio.current_task()) is not None and task.cancelling():
            raise asyncio.CancelledError
        writer = self._writer
        if writer is None or task is self._owner or not self._current():
            return AddResult("unknown")
        normalized = _normalize_add(self, expected, tags, expected_matches)
        if isinstance(normalized, AddResult):
            return normalized
        if expected._mutation is None or any(check._mutation != expected._mutation for check in expected_matches):
            return AddResult("conflict")
        result = AddResult("unknown")
        potential_mutation = None
        safe_to_release = False

        async def work(scope):
            nonlocal result, safe_to_release
            writer.require_verified_coverage()
            enrollment, counter = scope.generation
            if expected._mutation != (enrollment, counter - 1):
                result = AddResult("conflict")
                safe_to_release = True
                return result

            def request_export():
                nonlocal potential_mutation
                potential_mutation = scope.generation

            outcome = await scope.async_run_job(
                _add_specified, self, expected, normalized, expected_matches, request_export,
            )
            result = outcome.result
            safe_to_release = outcome.safe_to_release
            if result.artwork is not None:
                result = replace(result, artwork=replace(result.artwork, _mutation=scope.generation))
            return result

        async def verify(_scope):
            # The worker either verified its commit or finished before any write.
            return safe_to_release

        try:
            await writer.async_commit(work, verify)
            return result if self._current() else AddResult("unknown")
        except (OSError, RuntimeError, ServiceValidationError, WriterUncertain):
            return AddResult("unknown")
        finally:
            if potential_mutation is not None:
                # An export request does not grant admission or clear a hold.
                async_dispatcher_send(
                    self._hass, SIGNAL_VERIFIED_ARTWORK_EXPORT_REQUIRED, self.entry_id, potential_mutation,
                )

    @asynccontextmanager
    async def async_guard(self, *, external_writers_excluded: bool = False):
        """Serialize with the curator. Keep the scope on this task.

        The trusted caller must verify mount availability and exclude external
        file writers for the entire scope before opting in to file evidence or
        writes. This capability cannot certify an external publisher or mount.
        """
        if asyncio.current_task() is self._owner:
            raise RuntimeError("Do not nest the Library guard")
        refuse_uncovered_write(self._hass, "Legacy verified artwork guard")
        async with curator_lock(self._hass):
            refuse_uncovered_write(self._hass, "Legacy verified artwork guard")
            with self._guarded(external_writers_excluded is True) as scope:
                yield scope

    @asynccontextmanager
    async def _async_try_guard(self):
        """Try the same curator guard after the caller acquires its external lease."""
        lock = curator_lock(self._hass)
        if enrolled_writes_required(self._hass) or not await lock.try_acquire():
            yield None
            return
        try:
            with self._guarded(True) as scope:
                yield scope
        finally:
            lock.release()

    @contextmanager
    def _guarded(self, external_writers_excluded: bool, lease: _ReadLease | None = None) -> Iterator[GuardedArtwork]:
        scope = GuardedArtwork(self, external_writers_excluded, lease)
        self._issued_guard = scope
        self._owner = asyncio.current_task()
        try:
            yield scope
        finally:
            scope._closed = True
            self._issued_guard = None
            self._owner = None


class GuardedArtwork:
    """Operations on the guarded runtime. The scope cannot be passed to a task."""

    def __init__(
        self, capability: VerifiedArtwork, external_writers_excluded: bool, lease: _ReadLease | None = None,
    ):
        self._capability = capability
        self._external_writers_excluded = external_writers_excluded
        self._lease = lease
        self._closed = False

    def _active(self) -> bool:
        cap = self._capability
        return self._owned() and cap._current()

    def _owned(self) -> bool:
        cap = self._capability
        return not self._closed and cap._issued_guard is self and cap._owner is asyncio.current_task()

    def still_trusted(self) -> bool:
        """Recheck an enrolled read scope just before using its evidence."""
        return self.mutation_generation() is not None

    def mutation_generation(self) -> _MutationGeneration | None:
        """Return the enrollment and counter only under the current owned lease."""
        if self._owned() and self._lease is not None and (counter := self._lease.generation()) is not None:
            return self._lease.writer.storage.enrollment, counter
        return None

    async def _async_read[T](self, function, failure: T, *args) -> T:
        if not (self._active() if self._lease is None else self.still_trusted()):
            return failure
        cap = self._capability
        try:
            if self._lease is not None:
                args = (*args, True)
            result = await async_run_library_job(cap._hass, function, cap, *args)
        except (OSError, ValueError, sqlite3.Error):
            return failure
        if self._lease is None:
            return result if self._active() else failure
        if (generation := self.mutation_generation()) is None:
            return failure
        if isinstance(result, IdentityRead):
            return _stamp_identity(result, generation)
        if isinstance(result, TagMatches):
            return replace(result, _mutation=generation)
        if isinstance(result, dict):
            return {key: _stamp_identity(item, generation) for key, item in result.items()}
        return result

    async def async_read_exact(self, name: str) -> IdentityRead:
        """Read an exact registered name and its live file, without proving uniqueness."""
        if not self._external_writers_excluded or not _safe_name(name):
            return IdentityRead("unknown")
        return await self._async_read(_read_exact, IdentityRead("unknown"), name)

    async def async_find_content(self, sha256: str, size: int) -> IdentityRead:
        """Look for exact bytes across all registered rows within the scan bounds."""
        if not self._external_writers_excluded or not _valid_content(sha256, size):
            return IdentityRead("unknown")
        return await self._async_read(_find_content, IdentityRead("unknown"), sha256, size)

    async def async_lookup_many(self, identities: tuple[_Identity, ...]) -> dict[_Identity, IdentityRead] | None:
        """Read all exact-byte identities in one bounded scan, or return no evidence."""
        if not self._external_writers_excluded or not _valid_identities(identities):
            return None
        if not identities:
            active = self._active() if self._lease is None else self.still_trusted()
            return {} if active else None
        try:
            return await self._async_read(_find_many, None, identities)
        except Exception:
            return None

    async def async_combined_tag_matches(self, tag: str) -> TagMatches:
        """Read exact normalized combined-tag membership directly from the Primary."""
        try:
            if not _bounded_tag_text(tag):
                return TagMatches("unknown")
            (normalized,) = normalize_analysis_tags([tag])
        except ValueError:
            return TagMatches("unknown")
        return await self._async_read(_read_matches, TagMatches("unknown"), normalized)

    async def async_add_specified(
        self, expected: ArtworkEvidence, tags: list[str] | tuple[str, ...], *,
        expected_matches: tuple[TagMatches, ...] = (),
    ) -> AddResult:
        """Add approved specified tags, optionally comparing prior match sets atomically."""
        if (task := asyncio.current_task()) is not None and task.cancelling():
            raise asyncio.CancelledError
        cap = self._capability
        if (enrolled_writes_required(cap._hass) or self._lease is not None
                or not self._external_writers_excluded or not self._active()):
            return AddResult("unknown")
        normalized = _normalize_add(cap, expected, tags, expected_matches)
        if isinstance(normalized, AddResult):
            return normalized

        def _request_export(outcome: _AddOutcome) -> None:
            if outcome.export and cap._primary.exporter is not None:
                cap._primary.exporter.async_request()

        # Keep the export request tied to the actual worker result, even when
        # reporting a submission error or caller cancellation.
        job = submit_library_job(
            cap._hass, _add_specified, cap, expected, normalized, expected_matches, on_result=_request_export,
        )
        outcome = await async_wait_for_library_job(job)
        return outcome.result if self._active() else AddResult("unknown")


def _stamp_identity(result: IdentityRead, generation: _MutationGeneration) -> IdentityRead:
    if result.artwork is None:
        return result
    return replace(result, artwork=replace(result.artwork, _mutation=generation))


def _normalize_add(cap, expected, tags, expected_matches):
    if (
        type(expected) is not ArtworkEvidence
        or type(expected._version) is not _RowVersion
        or expected._version.generation is not cap._generation
        or not _safe_name(expected.name)
        or not _valid_content(expected.sha256, expected.size)
        or type(expected_matches) is not tuple
        or len(expected_matches) > MAX_TAG_FILE_ENTRIES
    ):
        return AddResult("conflict")
    for match in expected_matches:
        if type(match) is not TagMatches or match.status != "complete":
            return AddResult("unknown")
        if (
            match._generation is not cap._generation or match.epoch != expected.epoch
            or not isinstance(match.tag, str) or not 1 <= len(match.tag) <= 80
            or "," in match.tag or normalize_tag(match.tag) != match.tag
        ):
            return AddResult("conflict")
        try:
            match.tag.encode()
        except UnicodeError:
            return AddResult("conflict")
    try:
        if not isinstance(tags, (list, tuple)) or not 1 <= len(tags) <= MAX_TAG_FILE_ENTRIES:
            return AddResult("conflict")
        if any(not isinstance(tag, str) for tag in tags) or sum(map(len, tags)) > MAX_TAG_FILE_BYTES:
            return AddResult("conflict")
        # Reject overlong raw submissions, including excessive whitespace.
        if len(json.dumps({"tags": tags}, ensure_ascii=False).encode("utf-8")) > MAX_TAG_FILE_BYTES:
            return AddResult("conflict")
        return normalize_analysis_tags(list(tags))
    except ValueError:
        return AddResult("conflict")


def _bounded_tag_text(tag: object) -> bool:
    return isinstance(tag, str) and len(tag) <= MAX_TAG_FILE_BYTES and len(tag.encode()) <= MAX_TAG_FILE_BYTES


def _safe_name(name: object) -> bool:
    return (
        isinstance(name, str) and 0 < len(name) <= 255
        and not any(char in name for char in ("/", "\\", "\x00"))
        and is_library_image(name)
    )


def _valid_content(sha256: object, size: object) -> bool:
    return (
        type(sha256) is str and _SHA256.fullmatch(sha256) is not None
        and _valid_size(size)
    )


def _valid_size(size: object) -> bool:
    return type(size) is int and 0 < size <= DEFAULT_MAX_IMAGE_BYTES


def _valid_identities(identities: object) -> bool:
    return (
        type(identities) is tuple and len(identities) <= _MAX_LOOKUP_IDENTITIES
        and all(type(key) is tuple and len(key) == 2 and _valid_content(*key) for key in identities)
        and len(set(identities)) == len(identities)
    )


def _file_version(version: os.stat_result) -> tuple[int, int, int, int, int]:
    return version.st_dev, version.st_ino, version.st_size, version.st_mtime_ns, version.st_ctime_ns


class _Inventory:
    """Bounded view of the exact directory entries under a pinned root."""

    def __init__(
        self, fd: int, root: Path, version: os.stat_result, names: set[str], check: Callable[[], None] | None,
    ):
        self.fd = fd
        self.root = root
        self.version = version
        self.names = names
        self.hash_bytes = 0
        self._check = check

    def stat(self, name: str) -> os.stat_result:
        if self._check is not None:
            self._check()
        if name not in self.names:
            raise _Incomplete("Registered file has no exact directory entry")
        version = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        if not stat.S_ISREG(version.st_mode):
            raise _Incomplete("Registered entry is not a regular file")
        return version

    def digest(self, name: str, version: os.stat_result) -> str:
        self.hash_bytes += version.st_size
        if version.st_size > DEFAULT_MAX_IMAGE_BYTES or self.hash_bytes > _MAX_HASH_BYTES:
            raise _Incomplete("File scan exceeded its byte bound")
        digest = hashlib.sha256()
        with open_regular_local_file(Path(name), dir_fd=self.fd) as handle:
            if not same_file_version(version, os.fstat(handle.fileno())):
                raise _Incomplete("Registered file changed before read")
            remaining = version.st_size
            while remaining:
                if self._check is not None:
                    self._check()
                data = handle.read(min(_HASH_CHUNK, remaining))
                if not data:
                    raise _Incomplete("Registered file became shorter")
                digest.update(data)
                remaining -= len(data)
            if handle.read(1) or not same_file_version(version, os.fstat(handle.fileno())):
                raise _Incomplete("Registered file changed during read")
        if not same_file_version(version, self.stat(name)):
            raise _Incomplete("Registered file changed after read")
        return digest.hexdigest()


@contextmanager
def _inventory(cap: VerifiedArtwork, *, check: Callable[[], None] | None = None) -> Iterator[_Inventory]:
    path = Path(cap._primary.library_dir)
    root = ensure_allowed_local_path(cap._hass, path)
    if path != root:
        raise _Incomplete("Library root must be its exact canonical path")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        version = os.fstat(fd)
        names = set()
        with os.scandir(fd) as entries:
            for position, entry in enumerate(entries):
                if position >= _MAX_DIRECTORY_ENTRIES:
                    raise _Incomplete("Directory scan exceeded its entry bound")
                if check is not None:
                    check()
                names.add(entry.name)
        yield _Inventory(fd, root, version, names, check)
        if ensure_allowed_local_path(cap._hass, path) != root:
            raise _Incomplete("Library root changed during read")
        if not same_file_version(version, root.lstat()):
            raise _Incomplete("Library root changed during read")
    finally:
        os.close(fd)


@contextmanager
def _locked_db(
    cap: VerifiedArtwork, *, timeout: float = 5, read_only: bool = False,
) -> Iterator[sqlite3.Connection]:
    # An enrolled reader already excludes writers. Do not take a SQLite write
    # reservation or touch sidecars with only the shared gate.
    mode = "ro&immutable=1" if read_only else "rw"
    uri = Path(cap._primary.db_path).absolute().as_uri() + f"?mode={mode}"
    if read_only:
        timeout = 0
    with sqlite_connection(uri, uri=True, timeout=timeout) as conn:
        conn.row_factory = sqlite3.Row
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_ROW_BYTES)
        conn.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
        yield conn


def _epoch(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM library_meta WHERE key='epoch'").fetchone()
    if row is None or not isinstance(row[0], str) or not row[0]:
        raise _Incomplete("Library epoch unavailable")
    return row[0]


_IDENTITY_FIELDS = "rowid, name, file_path, revision"
_TAG_FIELDS = "name, tags, specified_tags, ai_tags"
_ROW_FIELDS = f"{_IDENTITY_FIELDS}, tags, specified_tags, ai_tags"


def _exact_row(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    return conn.execute(f"SELECT {_ROW_FIELDS} FROM local_art WHERE name=?", (name,)).fetchone()


def _rows(conn: sqlite3.Connection, fields: str) -> Iterator[sqlite3.Row]:
    for position, row in enumerate(conn.execute(f"SELECT {fields} FROM local_art ORDER BY rowid")):
        if position >= _MAX_ROWS:
            raise _Incomplete("Registered row scan exceeded its bound")
        yield row


def _file_name(inventory: _Inventory, row: sqlite3.Row) -> str:
    path = row["file_path"]
    if not isinstance(path, str):
        raise _Incomplete("Registered path unavailable")
    name = Path(path).name
    if (
        not _safe_name(name) or path != str(inventory.root / name)
        or row["name"] not in (None, name)
    ):
        raise _Incomplete("Registered row does not address an exact Library file")
    return name


def _origins(row: sqlite3.Row) -> TagMatch:
    name, combined, specified, ai = row["name"], row["tags"], row["specified_tags"], row["ai_tags"]
    if (
        not _safe_name(name) or (combined is not None and not isinstance(combined, str))
        or not isinstance(specified, str) or not isinstance(ai, str)
    ):
        raise _Incomplete("Named tag provenance unavailable")
    return TagMatch(name, combined, specified, ai)


def _evidence(
    cap: VerifiedArtwork, epoch: str, row: sqlite3.Row, inventory: _Inventory, version: os.stat_result, sha256: str,
) -> ArtworkEvidence:
    tags = _origins(row)
    if type(row["revision"]) is not int or version.st_size <= 0:
        raise _Incomplete("Registered row has no usable revision or image")
    return ArtworkEvidence(
        tags.name, tags.combined_tags, tags.specified_tags, tags.ai_tags, epoch,
        row["revision"], sha256, version.st_size,
        _RowVersion(cap._generation, row["rowid"], row["file_path"],
                    (inventory.version.st_dev, inventory.version.st_ino), _file_version(version)),
    )


def _read_exact(cap: VerifiedArtwork, name: str, read_only: bool = False) -> IdentityRead:
    with _locked_db(cap, read_only=read_only) as conn:
        epoch = _epoch(conn)
        row = _exact_row(conn, name)
        if row is None:
            return IdentityRead("absent", rows_examined=0)
        with _inventory(cap) as inventory:
            file_name = _file_name(inventory, row)
            version = inventory.stat(file_name)
            digest = inventory.digest(file_name, version)
            return IdentityRead("unique", _evidence(cap, epoch, row, inventory, version, digest), 1)


def _lookup_many(
    cap: VerifiedArtwork, conn: sqlite3.Connection, epoch: str, inventory: _Inventory, identities: tuple[_Identity, ...],
    *, prepared: _PreparedRows | None = None,
) -> dict[_Identity, IdentityRead]:
    requested = set(identities)
    sizes = {size for _, size in requested}
    # No entry means absent. A None entry means multiple registered files.
    matches: dict[_Identity, tuple[str | None, str, os.stat_result] | None] = {}
    scanned: list[tuple[str, os.stat_result]] = []
    for index, row in enumerate(_rows(conn, _IDENTITY_FIELDS)):
        name = _file_name(inventory, row)
        version = inventory.stat(name)
        scanned.append((name, version))
        if prepared is not None:
            prepared.record(row, name, version)
        if version.st_size not in sizes:
            continue
        digest = inventory.digest(name, version) if prepared is None else prepared.digest(index)
        key = (digest, version.st_size)
        if key in requested:
            matches[key] = None if key in matches else (row["name"], name, version)

    results = {}
    examined = len(scanned)
    evidence_bytes = 0
    for key in identities:
        if key not in matches:
            results[key] = IdentityRead("absent", rows_examined=examined)
            continue
        match = matches[key]
        if match is None:
            results[key] = IdentityRead("ambiguous", rows_examined=examined)
            continue
        row_name, name, version = match
        row = _exact_row(conn, row_name)
        if row is None:
            raise _Incomplete("Matched file has no exact row name")
        evidence_bytes += sum(len(value.encode()) for value in row if isinstance(value, str))
        if evidence_bytes > _MAX_IDENTITY_EVIDENCE_BYTES:
            raise _Incomplete("Identity evidence exceeded its byte bound")
        artwork = _evidence(cap, epoch, row, inventory, version, key[0])
        results[key] = IdentityRead("unique", artwork, examined)

    # Even a file that did not match by size or digest can change the result.
    for name, version in scanned:
        if not same_file_version(version, inventory.stat(name)):
            raise _Incomplete("Registered file changed during the scan")
    return results


def _find_many(
    cap: VerifiedArtwork, identities: tuple[_Identity, ...], read_only: bool = False,
) -> dict[_Identity, IdentityRead]:
    with _locked_db(cap, read_only=read_only) as conn, _inventory(cap) as inventory:
        return _lookup_many(cap, conn, _epoch(conn), inventory, identities)


def _find_content(cap: VerifiedArtwork, sha256: str, size: int, read_only: bool = False) -> IdentityRead:
    key = (sha256, size)
    return _find_many(cap, (key,), read_only)[key]


def _tag_matches(
    cap: VerifiedArtwork, conn: sqlite3.Connection, epoch: str, tags: set[str],
) -> dict[str, TagMatches]:
    matches: dict[str, list[TagMatch]] = {tag: [] for tag in tags}
    examined = text_bytes = 0
    for row in _rows(conn, _TAG_FIELDS):
        examined += 1
        # Charge all selected text, even for rows that do not match. SQLite
        # returns those origins as part of the same scan.
        text_bytes += sum(len(value.encode()) for value in row if isinstance(value, str))
        if text_bytes > _MAX_TAG_SCAN_BYTES:
            raise _Incomplete("Combined-tag scan exceeded its byte bound")
        raw = row["tags"]
        if raw is not None and not isinstance(raw, str):
            raise _Incomplete("Combined tags unavailable")
        matched = tags.intersection(known_tags([raw]))
        if matched:
            origins = _origins(row)
            for tag in matched:
                matches[tag].append(origins)
    return {
        tag: TagMatches("complete", tag, epoch, tuple(sorted(items, key=lambda item: item.name)), examined, cap._generation)
        for tag, items in matches.items()
    }


def _read_matches(cap: VerifiedArtwork, tag: str, read_only: bool = False) -> TagMatches:
    with _locked_db(cap, read_only=read_only) as conn:
        return _tag_matches(cap, conn, _epoch(conn), {tag})[tag]


def _same_row(expected: ArtworkEvidence, current: ArtworkEvidence) -> bool:
    return (
        expected.epoch == current.epoch and expected.name == current.name
        and expected.revision == current.revision and expected._version == current._version
        and expected.sha256 == current.sha256 and expected.size == current.size
    )


def _write_tags(conn: sqlite3.Connection, current: ArtworkEvidence, missing: list[str]) -> tuple[TagMatch, int]:
    specified = ",".join(part for part in (current.specified_tags, *missing) if part)
    combined = library_db.combine_tags(specified, current.ai_tags)
    revision = current.revision
    if combined == current.combined_tags:
        conn.execute("UPDATE local_art SET specified_tags=? WHERE rowid=?", (specified, current._version.rowid))
    else:
        revision = library_db.max_revision(conn) + 1
        conn.execute(
            "UPDATE local_art SET specified_tags=?, tags=? WHERE rowid=?",
            (specified, combined, current._version.rowid),
        )
    return TagMatch(current.name, combined, specified, current.ai_tags), revision


def _add_specified(
    cap: VerifiedArtwork, expected: ArtworkEvidence, tags: list[str], checks: tuple[TagMatches, ...],
    request_export: Callable[[], None] | None = None,
) -> _AddOutcome:
    enrolled = request_export is not None
    export = False
    started_write = False
    try:
        with _locked_db(cap, timeout=0 if enrolled else 5) as conn:
            epoch = _epoch(conn)
            row = _exact_row(conn, expected.name)
            if (
                epoch != expected.epoch or row is None or row["revision"] != expected.revision
                or row["rowid"] != expected._version.rowid or row["file_path"] != expected._version.path
            ):
                return _AddOutcome(AddResult("conflict"))
            with _inventory(cap) as inventory:
                key = (expected.sha256, expected.size)
                lookup = _lookup_many(cap, conn, epoch, inventory, (key,))[key]
                current = lookup.artwork
                if current is None or not _same_row(expected, current):
                    return _AddOutcome(AddResult("conflict"))
                origins = _origins(row)
                if enrolled and origins != TagMatch(
                    expected.name, expected.combined_tags, expected.specified_tags, expected.ai_tags,
                ):
                    return _AddOutcome(AddResult("conflict"))
                if checks:
                    matches = _tag_matches(cap, conn, epoch, {check.tag for check in checks})
                    if any(matches[check.tag].matches != check.matches for check in checks):
                        return _AddOutcome(AddResult("conflict"))
                specified = known_tags([current.specified_tags])
                missing = [tag for tag in tags if tag not in specified]
                revision = current.revision
                if missing:
                    started_write = True
                    origins, revision = _write_tags(conn, current, missing)
                stored = _exact_row(conn, current.name)
                if (
                    stored is None or _origins(stored) != origins or stored["revision"] != revision
                    or stored["rowid"] != row["rowid"] or stored["file_path"] != row["file_path"]
                    or _epoch(conn) != epoch
                    or _file_version(inventory.stat(current.name)) != current._version.file
                ):
                    raise _Incomplete("Pre-commit evidence changed")
            # Preserve the legacy request for a possible revision-neutral commit.
            export = bool(missing) and revision == current.revision
            try:
                conn.commit()
            except BaseException:
                # SQLite rolls back an open transaction on exit. If the
                # transaction already ended, a failed acknowledgement can
                # still mean that the change committed.
                if started_write and request_export is not None and not conn.in_transaction:
                    request_export()
                raise
            if started_write and request_export is not None:
                request_export()
        readback = (
            _find_content(cap, expected.sha256, expected.size, True) if enrolled
            else _find_content(cap, expected.sha256, expected.size)
        )
        after = readback.artwork
        if (
            after is None or after.epoch != epoch or after.revision != revision
            or after.name != current.name or after._version != current._version
            or (enrolled and TagMatch(after.name, after.combined_tags, after.specified_tags, after.ai_tags) != origins)
            or not set(tags).issubset(known_tags([after.specified_tags]))
        ):
            return _AddOutcome(AddResult("unknown"), export, safe_to_release=not started_write)
        return _AddOutcome(AddResult("added" if missing else "already_specified", after), export)
    except (OSError, ValueError, sqlite3.Error):
        return _AddOutcome(AddResult("unknown"), export, safe_to_release=not started_write)
