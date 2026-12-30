"""Offline admission for the Primary's existing external coordination gate."""

import asyncio
import logging
import os
import re
import sqlite3
import stat
from collections.abc import Mapping
from contextlib import ExitStack, asynccontextmanager, closing, contextmanager
from contextvars import ContextVar
from functools import partial
from pathlib import Path

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError, ServiceValidationError

from . import inbox_coordination as gate
from . import library_db
from .async_settlement import Drain, async_settle
from .const import CONF_INBOX_COORDINATION_DIR, CONF_ROLE, DB_DIR, DB_FILE, DOMAIN, ROLE_PRIMARY
from .file_access import is_enrolled_image_name, is_single_link_regular_file
from .library_guard import LibraryReadBusy, async_run_library_job, curator_lock, submit_library_job
from .log_safety import exception_message_for_log
from .roles import library_entry, library_runtime

ENROLLMENT_OPTION = "primary_writer_enrollment"
VERIFIED_ARTWORK_COVERAGE_VERSION = 1
_STARTUP_MODE = "primary_writer_startup_mode"
_STARTUP_STORAGE = "primary_writer_startup_storage"
_SEEN_GENERATIONS = "primary_writer_seen_generations"
_GENERATION_FILE = "gate.generation"
_GENERATION = re.compile(rb"frame-curator-generation-v1 ([0-9a-f]{32}) (0|[1-9][0-9]{0,18})\n")
_CONTINUITY_FILE = "continuity.record"
_COUNTER_MAX = 2**63 - 1
_RESERVED_HOLD = object()
_ACTIVE_PRIMARY = ContextVar("frame_curator_primary_write", default=None)
_REQUIRED_PINS = {"gate", "lock", "library", "inbox", "database_dir", "database"}
_RECOVERY_PINS = {"export_dir", "restore_check_dir"}
_LOGGER = logging.getLogger(__name__)
PURGE_REFUSAL = "no verified export under the same admission covers the Primary and separate frame history"
UNLINK_REFUSAL = "filesystem unlink has no durable recovery across the SQLite commit and frame tracking"


class WriterBlocked(ServiceValidationError):
    """The common writer scope could not admit a commit."""


class WriterGenerationChanged(WriterBlocked):
    """Another admitted write advanced the generation during preparation."""


class WriterUncertain(HomeAssistantError):
    """The caller must reconcile before further Primary writes."""


class WriterReadBusy(WriterBlocked, LibraryReadBusy):
    """A participant owns a lock or reserved the next turn."""


def _generation_history(hass):
    return hass.data.setdefault(DOMAIN, {}).setdefault(_SEEN_GENERATIONS, {})


def _invalidate_enrollment(hass, enrollment):
    """Require a new enrollment after a loss of continuity in this HA process."""
    _generation_history(hass)[enrollment] = None


def _require_continuity(hass, enrollment):
    history = _generation_history(hass)
    if enrollment in history and history[enrollment] is None:
        raise WriterBlocked("Primary mutation continuity failed; re-enrollment is required")


def _observe_generation(hass, enrollment, counter, records=None):
    """Detect observed rollback or gate replacement across local coordinators."""
    history = _generation_history(hass)
    previous = history.get(enrollment, (0, None))
    if previous is None or previous[1] is _RESERVED_HOLD or counter < previous[0] or (
        counter == previous[0] and records is not None and previous[1] not in (None, records)
    ):
        history[enrollment] = None
        raise WriterBlocked("Primary mutation continuity failed; re-enrollment is required")
    if counter > previous[0] or records is not None:
        history[enrollment] = counter, records


def _record_version(version):
    return version.st_dev, version.st_ino, version.st_mtime_ns, version.st_ctime_ns


def _continuity_record(enrollment, counter, records=None):
    prefix = f"frame-curator-continuity-v1 {enrollment} {counter}"
    if records is None:
        return f"{prefix} active\n".encode("ascii")
    identities = " ".join(str(value) for record in records for value in record)
    return f"{prefix} clean {identities}\n".encode("ascii")


def require_startup_mode(hass, enrolled):
    """A mode change needs a cold start, with the previous writers stopped."""
    data = hass.data.setdefault(DOMAIN, {})
    if _STARTUP_MODE in data and data[_STARTUP_MODE] != enrolled:
        raise ConfigEntryError("Primary writer enrollment changes require an offline restart")
    data[_STARTUP_MODE] = enrolled


def enrolled_writes_required(hass):
    """Fail closed during pending enrollment, retirement, or option changes."""
    if getattr(hass, "data", {}).get(DOMAIN, {}).get(_STARTUP_MODE) is True:
        return True
    entry = library_entry(hass) if getattr(hass, "config_entries", None) is not None else None
    return (entry is not None and entry.data.get(CONF_ROLE) == ROLE_PRIMARY
            and ENROLLMENT_OPTION in entry.options)


def refuse_uncovered_write(hass, operation, *, reason=None):
    """Stop an uncovered writer before it can touch Primary storage."""
    if enrolled_writes_required(hass):
        message = f"{operation} is disabled while the Primary uses writer enrollment"
        raise WriterBlocked(f"{message}: {reason}" if reason else message)


def validate_frame_write_path(hass, db_path):
    """Keep frame-only tracking outside the gate, with a separate DB name."""
    # Runs in the DB worker. Use the sticky startup fence, not the HA
    # config-entry registry, which is owned by the event loop.
    if getattr(hass, "data", {}).get(DOMAIN, {}).get(_STARTUP_MODE) is not True:
        return
    runtime = library_runtime(hass)
    primary = getattr(runtime, "primary", None)
    if primary is None or primary.writer is None:
        raise WriterBlocked("Frame storage is unavailable during Primary enrollment")
    if getattr(runtime, "frame_storage", None) is not None:
        runtime.frame_storage.validate_frame(db_path)
        return
    storage = primary.writer.storage
    path = _absolute_path(db_path)
    folder = storage.database.parent
    stem = storage.database.stem
    if (path.parent != folder or not path.name.startswith(f"{stem}_") or path.suffix != storage.database.suffix
            or any(path.is_relative_to(root) for root in (storage.gate_path, storage.library, storage.inbox))):
        raise WriterBlocked("Frame storage must be separate from enrolled Primary storage")
    errors = []
    with ExitStack() as stack:
        directory = gate._open_directory(folder, stack, errors, private=False)
        storage._require_pin(directory, "database_dir")
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                info = os.stat(path.name + suffix, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise WriterBlocked("Frame storage has an unsafe file or sidecar")
    if errors:
        raise WriterBlocked("Frame storage descriptor cleanup failed")


@asynccontextmanager
async def try_reader_curator(hass, release_shared):
    """From an already-held shared gate, try the guard without a queue entry."""
    guard = curator_lock(hass)
    if not await guard.try_acquire():
        release_shared()
        yield False
        return
    try:
        yield True
    finally:
        try:
            release_shared()
        finally:
            guard.release()


def _absolute_path(value):
    path = Path(value)
    if path.anchor != "/" or not path.parts[1:] or ".." in path.parts:
        raise WriterBlocked("Primary writer storage path unavailable")
    return path


def _read_generation(directory, mount_id, enrollment):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(_GENERATION_FILE, flags, dir_fd=directory)
        try:
            gate._require_private_regular_file(fd, mount_id)
            if os.fstat(fd).st_nlink != 1:
                raise WriterBlocked("Primary mutation generation aliases another file")
            match = _GENERATION.fullmatch(os.read(fd, 100))
        finally:
            os.close(fd)
    except (OSError, gate.CoordinationBlocked) as err:
        raise WriterBlocked("Primary mutation generation unavailable") from err
    if match is None or match[1] != enrollment.encode("ascii"):
        raise WriterBlocked("Invalid Primary mutation generation")
    counter = int(match[2])
    if counter > _COUNTER_MAX:
        raise WriterBlocked("Invalid Primary mutation generation")
    return counter


def _require_no_database_sidecars(database_dir, filename):
    for suffix in ("-wal", "-shm", "-journal"):
        try:
            os.stat(filename + suffix, dir_fd=database_dir, follow_symlinks=False)
        except FileNotFoundError:
            continue
        raise WriterBlocked("Primary schema requires offline SQLite recovery")


@contextmanager
def _read_rollback_database(database, database_dir, filename):
    """Open the pinned inode via SQLite without creating database sidecars."""
    try:
        _require_no_database_sidecars(database_dir, filename)
        uri = f"file:/proc/self/fd/{database}?mode=ro"
        # SQLite owns every data descriptor. The exclusive pager mode keeps
        # the WAL index in memory if SQLite encounters a WAL header, so this
        # read-only connection cannot create WAL or shared-memory sidecars.
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as actual:
            if (actual.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone() != ("exclusive",)
                    or actual.execute("PRAGMA journal_mode").fetchone() != ("delete",)):
                raise WriterBlocked("Primary schema requires an offline rollback-journal database")
            yield actual
    except sqlite3.Error as err:
        raise WriterBlocked("Primary schema unavailable") from err


def _require_database_state(database, database_dir, filename, *, check_schema=False, media_root=None):
    """Validate the pinned database with a read-only connection that creates no sidecars."""
    with _read_rollback_database(database, database_dir, filename) as actual:
        if check_schema:
            with closing(sqlite3.connect(":memory:")) as expected:
                library_db.ensure_library_schema(expected)
                _compare_schema(actual, expected)
        if media_root is not None:
            _require_registered_media(actual, *media_root)
        _require_revision_floor(actual)


def _compare_schema(actual, expected):
    """Compare the schema to the current initializer without modifying it."""
    message = "Primary schema does not match Frame Curator 4.9.0. Migrate the database offline with 4.9.0 before re-enrollment."

    def columns(connection, table):
        return {row[1:] for row in connection.execute(f"PRAGMA table_xinfo({table})")}

    objects = "SELECT type, name, sql FROM sqlite_schema WHERE sql IS NOT NULL"
    present = {(kind, name): sql for kind, name, sql in actual.execute(objects)}
    for kind, name, sql in expected.execute(objects):
        if (kind, name) not in present:
            raise WriterBlocked(message)
        if kind == "table":
            actual_columns = columns(actual, name)
            expected_columns = columns(expected, name)
            # Suppression did not exist in earlier enrolled databases. Only
            # an admitted tag edit needs to add the missing optional column.
            if name == "local_art" and not any(col[0] == "suppressed_tags" for col in actual_columns):
                expected_columns = {col for col in expected_columns if col[0] != "suppressed_tags"}
            if actual_columns != expected_columns:
                raise WriterBlocked(message)
        elif present[kind, name] != sql:
            raise WriterBlocked(message)
    epoch = actual.execute("SELECT value FROM library_meta WHERE key = 'epoch'").fetchone()
    if (not epoch or not isinstance(epoch[0], str) or not epoch[0]
            or actual.execute("SELECT 1 FROM local_art WHERE revision IS NULL LIMIT 1").fetchone()):
        raise WriterBlocked(message)


def _require_registered_media(conn, library, root_fd):
    """Admit only exact, unaliased entries of the pinned Library directory."""
    root_mount = gate._mount_id(root_fd)
    names = set(os.listdir(root_fd))
    for name, file_path in conn.execute("SELECT name, file_path FROM local_art"):
        if not is_enrolled_image_name(name) or name not in names or file_path != str(library / name):
            raise WriterBlocked("Primary registered media must use its exact Library name and path")
        _require_media_version(root_fd, name, root_mount)


def _require_media_version(root_fd, name, root_mount, *, single_link=True):
    """Inspect an already validated exact basename without following aliases."""
    try:
        fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=root_fd)
        try:
            info = os.fstat(fd)
            regular = is_single_link_regular_file(info) if single_link else stat.S_ISREG(info.st_mode)
            if not regular or gate._mount_id(fd) != root_mount:
                raise WriterBlocked("Primary registered media has an unsafe Library entry")
            return info
        finally:
            os.close(fd)
    except OSError as err:
        raise WriterBlocked("Primary registered media is unavailable in the pinned Library") from err


def _require_revision_floor(conn):
    row = conn.execute("SELECT value FROM library_meta WHERE key = 'next_revision'").fetchone()
    if (not row or not isinstance(row[0], str) or not re.fullmatch(r"[1-9][0-9]{0,18}", row[0])
            or int(row[0]) >= _COUNTER_MAX):
        raise WriterBlocked("Primary next revision is invalid or exhausted")
    (newest,) = conn.execute(
        "SELECT MAX(revision) FROM (SELECT MAX(revision) AS revision FROM local_art "
        "UNION ALL SELECT MAX(revision) FROM local_art_deleted)",
    ).fetchone()
    if newest is not None and (type(newest) is not int or int(row[0]) <= newest):
        raise WriterBlocked("Primary next revision does not exceed the newest artwork or deletion revision")


class WriterStorage:
    """Configured paths and identities from offline enrollment."""

    def __init__(self, enrollment, gate_path, library, inbox, database, excluded=(), *, export_dir=None):
        try:
            self.gate_path, self.library, self.inbox, self.database = map(
                _absolute_path, (gate_path, library, inbox, database),
            )
            self.excluded = (self.library, self.inbox, self.database.parent, *map(_absolute_path, excluded))
            self.export_dir = _absolute_path(export_dir) if export_dir is not None else None
        except (TypeError, ValueError) as err:
            raise WriterBlocked("Primary writer storage path unavailable") from err
        (self.enrollment, self._boot_id, self._namespace, self._pins,
          self.restore_check_dir, self.coverage_version, self.continuity_dir) = self._enrollment_identity(enrollment)
        self.recovery_outputs = tuple(path for path in (self.export_dir, self.restore_check_dir) if path is not None)
        # The config root includes the database plus other HA restore targets.
        protected = (self.gate_path, self.database.parent.parent, *self.excluded, *self.recovery_outputs)
        if any(self.continuity_dir.is_relative_to(root) or root.is_relative_to(self.continuity_dir)
               for root in protected):
            raise WriterBlocked("Primary continuity directory overlaps protected storage")
        self.gate_exclusions = (*self.excluded, *self.recovery_outputs, self.continuity_dir)
        self._active_counter = None

    @staticmethod
    def _enrollment_identity(enrollment):
        """Normalize the same enrollment fields for setup and commit admission."""
        try:
            if not isinstance(enrollment, Mapping):
                raise ValueError
            enrollment_id = enrollment["id"]
            boot_id = enrollment["boot_id"]
            namespace = enrollment["mount_namespace"]
            coverage = enrollment.get("coverage_version")
            if (not re.fullmatch(r"[0-9a-f]{32}", enrollment_id)
                    or not isinstance(boot_id, str) or not boot_id
                    or type(namespace) is not int or namespace <= 0
                    or (coverage is not None and (type(coverage) is not int or coverage <= 0))):
                raise ValueError
            pins = {name: tuple(pin) for name, pin in enrollment["pins"].items()}
            if not _REQUIRED_PINS <= pins.keys() <= _REQUIRED_PINS | _RECOVERY_PINS:
                raise ValueError
            continuity = _absolute_path(enrollment["continuity_dir"])
            pins["continuity"] = tuple(enrollment["continuity_pin"])
            check_configured = "restore_check_dir" in enrollment
            check_dir = enrollment.get("restore_check_dir")
            if check_configured != ("restore_check_dir" in pins) or (check_configured and not isinstance(check_dir, str)):
                raise WriterBlocked("Supply both the restore_check_dir path and pin, or omit both")
            check_dir = _absolute_path(check_dir) if check_configured else None
            if any(
                len(pin) != 3 or any(type(part) is not int or part <= 0 for part in pin)
                for pin in pins.values()
            ):
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise WriterBlocked("Primary writer enrollment or storage pins unavailable") from err
        return enrollment_id, boot_id, namespace, pins, check_dir, coverage, continuity

    def require_enrollment(self, enrollment):
        """Reject absent or changed entry enrollment before opening the gate."""
        if self._enrollment_identity(enrollment) != (
            self.enrollment, self._boot_id, self._namespace, self._pins,
            self.restore_check_dir, self.coverage_version, self.continuity_dir,
        ):
            raise WriterBlocked("Primary writer enrollment does not match the configured storage")

    def has_recovery_pin(self, kind):
        return kind in _RECOVERY_PINS and kind in self._pins

    def require_startup_storage(self, hass):
        """Repin or replace enrolled storage only at an offline restart."""
        identity = (
            self.enrollment, self._boot_id, self._namespace, self._pins,
            self.gate_path, self.database, self.excluded, self.export_dir, self.restore_check_dir, self.coverage_version,
            self.continuity_dir,
        )
        data = hass.data[DOMAIN]
        if data.setdefault(_STARTUP_STORAGE, identity) != identity:
            raise ConfigEntryError("Changing enrolled Primary storage pins or paths requires offline maintenance and restart")

    def _require_pin(self, fd, name, mounts=None):
        info = os.fstat(fd)
        pin = (int(gate._require_local_mount(fd, mounts)), info.st_dev, info.st_ino)
        if self._pins[name] != pin:
            raise WriterBlocked(f"Primary writer storage pins changed: {name}")

    def _open_storage(self, stack, errors, *, cold, expected_state=gate.READY, shared=False, receipt_only=False):
        try:
            directory, lock, mount_id = gate._open_gate(
                str(self.gate_path), self.gate_exclusions,
                stack, errors, read_only=cold, expected_state=expected_state, shared=shared,
            )
            database, database_dir, library = self._validate_storage(directory, lock, stack, errors)
            counter = _read_generation(directory, mount_id, self.enrollment)
            if counter == _COUNTER_MAX and expected_state == gate.READY:
                raise WriterBlocked("Primary mutation generation exhausted")
            if expected_state == gate.CONSUMER_HOLD and self._active_counter != counter:
                raise WriterBlocked("Primary reservation does not own the active continuity record")
            if not receipt_only:
                self._check_continuity_record(counter, self._gate_records(directory), cold=cold)
            media_root = (self.library, library) if cold and not receipt_only else None
            _require_database_state(database, database_dir, self.database.name, check_schema=cold, media_root=media_root)
            return directory, lock, mount_id, counter, database, database_dir
        except (OSError, ValueError, RuntimeError) as err:
            raise WriterBlocked("Primary writer storage unavailable") from err

    def _open_database_identity(self, *, directory=None, mounts=None):
        # A regular fd close releases this process's SQLite POSIX locks,
        # even if SQLite opened its own fds. O_PATH only pins the identity.
        path = self.database.name if directory is not None else self.database
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise WriterBlocked("Primary writer database identity unavailable")
            self._require_pin(fd, "database", mounts)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _validate_storage(self, directory, lock, stack, errors):
        self.require_mount_namespace()
        # Check the name as well as the held descriptors. An old lock inode
        # remains lockable after an out-of-band replacement of the path.
        gate_dir = gate._open_directory(self.gate_path, stack, errors)
        gate_lock = gate._track_close(
            stack, os.open("gate.lock", os.O_PATH | os.O_NOFOLLOW, dir_fd=gate_dir), "lock identity", errors,
        )
        mounts = gate._local_mounts()
        for fd, name in ((directory, "gate"), (gate_dir, "gate"), (lock, "lock"), (gate_lock, "lock")):
            self._require_pin(fd, name, mounts)
        library = gate._open_directory(self.library, stack, errors, private=False)
        self._require_pin(library, "library", mounts)
        inbox = gate._open_directory(self.inbox, stack, errors, private=False)
        self._require_pin(inbox, "inbox", mounts)
        parent = gate._open_directory(self.database.parent, stack, errors, private=False)
        self._require_pin(parent, "database_dir", mounts)
        database = gate._track_close(
            stack, self._open_database_identity(directory=parent, mounts=mounts), "database", errors,
        )
        return database, parent, library

    def require_mount_namespace(self):
        if (self._boot_id != gate._proc_text("/proc/sys/kernel/random/boot_id", 100).strip()
                or self._namespace != os.stat("/proc/self/ns/mnt").st_ino):
            raise WriterBlocked("Primary writer mount namespace pins changed")

    def _probe(self, stack, errors, cold=True):
        directory, _, mount_id, counter, _, _ = self._open_storage(stack, errors, cold=cold)
        if cold:
            from .inbox_handoff import _prune_verified

            gate._remove_stale_temporaries(directory)
            with self._continuity_directory() as independent:
                gate._remove_stale_temporaries(independent)
            _prune_verified(directory, mount_id, counter, self.enrollment)
        return counter, self._gate_records(directory)

    async def async_probe(self, hass):
        """Probe under the curator guard before any startup storage mutation."""
        async with curator_lock(hass):
            gate.require_local_fence(hass)
            _require_continuity(hass, self.enrollment)
            errors = []
            with ExitStack() as stack:
                counter, records = await async_run_library_job(hass, self._probe, stack, errors)
                _observe_generation(hass, self.enrollment, counter, records)
            if errors:
                raise WriterBlocked("Primary writer probe descriptor cleanup failed")

    def _gate_records(self, directory):
        records = []
        for name in ("gate.state", _GENERATION_FILE):
            version = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(version.st_mode) or version.st_nlink != 1:
                raise WriterBlocked("Primary gate record has an unsafe file identity")
            records.append(_record_version(version))
        return tuple(records)

    @contextmanager
    def _continuity_directory(self):
        errors = []
        with ExitStack() as stack:
            directory = gate._open_directory(self.continuity_dir, stack, errors)
            self._require_pin(directory, "continuity", gate._local_mounts())
            info = os.fstat(directory)
            if stat.S_IMODE(info.st_mode) != 0o700 or any(
                (info.st_dev, info.st_ino) == pin[1:] for name, pin in self._pins.items() if name != "continuity"
            ):
                raise WriterBlocked("Primary continuity directory has an unsafe identity or mode")
            yield directory
        if errors:
            raise WriterBlocked("Primary continuity directory descriptor cleanup failed")

    def _expect_continuity(self, directory, counter, records, *, cold=False):
        """A cold process can use only a clean certificate for the exact gate."""
        if not cold and self._active_counter is not None:
            if counter != self._active_counter:
                raise WriterBlocked("Primary continuity counter changed during the active session")
            records = None
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(_CONTINUITY_FILE, flags, dir_fd=directory)
        try:
            gate._require_private_regular_file(fd, gate._mount_id(directory))
            if os.fstat(fd).st_nlink != 1 or os.read(fd, 512) != _continuity_record(self.enrollment, counter, records):
                raise WriterBlocked("Primary continuity record disagrees with the enrollment, generation or state")
        finally:
            os.close(fd)

    def _check_continuity_record(self, counter, records, *, cold=False):
        with self._continuity_directory() as independent:
            self._expect_continuity(independent, counter, records, cold=cold)

    def _reader_snapshot(self, directory, lock, mount_id, errors=None):
        """Check current pins, gate state and generation under shared exclusion."""
        if errors is None:
            errors = []
        with ExitStack() as check:
            database, parent, _ = self._validate_storage(directory, lock, check, errors)
            _require_no_database_sidecars(parent, self.database.name)
            gate._require_private_regular_file(lock, mount_id)
            records = self._gate_records(directory)
            if gate._read_state(directory, mount_id) != gate.READY:
                raise WriterBlocked("Primary writer state is not ready")
            counter = _read_generation(directory, mount_id, self.enrollment)
            self._check_continuity_record(counter, records)
            version = _record_version(os.fstat(database))
        if errors or counter == _COUNTER_MAX:
            raise WriterBlocked("Primary reader storage unavailable")
        return counter, records, version

    def _reader_watch(self):
        """Collect only file identities for the non-yielding last check."""
        files = (
            self.gate_path / "gate.state", self.gate_path / _GENERATION_FILE,
            self.gate_path / "gate.lock", self.continuity_dir / _CONTINUITY_FILE,
            self.database, self.database.parent,
        )
        roots = (self.gate_path, self.continuity_dir, self.library, self.inbox, "/proc/self/ns/mnt")
        return (
            tuple(_record_version(os.stat(path, follow_symlinks=False)) for path in files),
            tuple((info.st_dev, info.st_ino) for info in map(os.stat, roots)),
        )

    def _admit_reader(self, descriptors, errors):
        before = self._reader_watch()
        counter, records, _ = self._reader_snapshot(*descriptors, errors=errors)
        if self._reader_watch() != before:
            raise WriterBlocked("Primary reader storage changed during admission")
        return counter, records, before

    def _activate_continuity(self, directory, counter):
        with self._continuity_directory() as independent:
            self._expect_continuity(independent, counter - 1, self._gate_records(directory))
            gate._replace_gate_file(independent, _CONTINUITY_FILE, _continuity_record(self.enrollment, counter))
        self._active_counter = counter

    def _begin(self, directory, counter, *, producer_records=None):
        if producer_records is None:
            self._activate_continuity(directory, counter)
        else:
            if self._gate_records(directory) != producer_records or self._active_counter != counter:
                raise WriterUncertain("The producer hold, generation or continuity ownership changed")
            self._check_continuity_record(counter, producer_records)
        gate._write_state(directory, gate.CONSUMER_HOLD)
        record = f"frame-curator-generation-v1 {self.enrollment} {counter}\n"
        gate._replace_gate_file(directory, _GENERATION_FILE, record.encode("ascii"))
        return self._gate_records(directory)

    def _finish(self, directory, lock, mount_id, counter, hold_records, *, before_ready=None):
        errors = []
        with ExitStack() as check:
            self._validate_storage(directory, lock, check, errors)
            if (gate._read_state(directory, mount_id) != gate.CONSUMER_HOLD
                    or _read_generation(directory, mount_id, self.enrollment) != counter
                    or self._gate_records(directory) != hold_records):
                raise WriterUncertain("Primary gate or mutation generation changed during the commit")
            self._check_continuity_record(counter, hold_records)
        if errors:
            raise WriterUncertain("Primary writer verification could not close its descriptors")
        if before_ready is not None:
            before_ready()
            if self._gate_records(directory) != hold_records:
                raise WriterUncertain("Primary gate or mutation generation changed before ready")
            self._check_continuity_record(counter, hold_records)
        gate._write_state(directory, gate.READY)
        ready_records = self._gate_records(directory)
        if ready_records[1] != hold_records[1]:
            raise WriterUncertain("Primary mutation generation changed during finalization")
        return ready_records

    def _checkpoint(self, expected):
        """Certify only the last locally settled commit, after the runtime drains."""
        errors = []
        with ExitStack() as stack:
            directory, lock, mount_id = gate._open_gate(
                str(self.gate_path), self.gate_exclusions, stack, errors, read_only=True,
            )
            counter, records, _ = self._reader_snapshot(directory, lock, mount_id)
            if (counter, records) != expected or counter != self._active_counter:
                raise WriterBlocked("Primary continuity checkpoint cannot confirm the settled commit")
            with self._continuity_directory() as independent:
                self._expect_continuity(independent, counter, records)
                try:
                    gate._replace_gate_file(
                        independent, _CONTINUITY_FILE, _continuity_record(self.enrollment, counter, records),
                    )
                except OSError:
                    # An unacknowledged checkpoint must not replace the active record.
                    try:
                        gate._replace_gate_file(
                            independent, _CONTINUITY_FILE, _continuity_record(self.enrollment, counter),
                        )
                    except OSError:
                        os.unlink(_CONTINUITY_FILE, dir_fd=independent)
                        os.fsync(independent)
                    raise
                # Publication and its directory sync succeeded. Later close
                # errors can no longer change the settled gate or certificate.
                self._active_counter = None
        if errors:
            raise WriterBlocked("Primary continuity checkpoint descriptor cleanup failed")


class _ReadLease:
    """The acquiring task owns these descriptors until its read jobs settle."""

    def __init__(self, writer, stack, counter, watch):
        self.writer = writer
        self._stack = stack
        self._counter = counter
        self._owner = asyncio.current_task()
        self._watch = watch
        self._revoked = False

    def generation(self):
        """Revalidate synchronously for a reply which must not yield."""
        if self._revoked or self._owner is not asyncio.current_task():
            return None
        writer = self.writer
        try:
            writer.require_verified_coverage()
        except ServiceValidationError:
            self._revoked = True
            return None
        enrollment = writer.storage.enrollment
        try:
            if writer.storage._reader_watch() != self._watch:
                raise WriterBlocked("Primary storage changed under the shared lease")
        except (OSError, ValueError, RuntimeError, ServiceValidationError):
            _invalidate_enrollment(writer._hass, enrollment)
            self._revoked = True
            return None
        return self._counter

    def release(self):
        self._revoked = True
        self._stack.close()


class WriteScope:
    """Explicit authority for the commit owner and its structured children."""

    def __init__(self, hass, generation, children):
        self._hass = hass
        self._generation = generation
        self._children = children
        self._owners = {asyncio.current_task()}
        self._child_tasks = set()
        self._first_job_failure: BaseException | None = None
        self._before_ready = None

    @property
    def generation(self):
        return self._generation

    def _require_owner(self):
        if asyncio.current_task() not in self._owners:
            raise WriterBlocked("Primary write scope is not owned by this task")

    def check_before_ready(self, function, *args):
        """Register one synchronous check for the final publication worker."""
        self._require_owner()
        if self._children is not None or self._before_ready is not None:
            raise WriterBlocked("A Primary final publication check must be set once during verification")
        self._before_ready = partial(function, *args)

    async def async_run_job(self, function, *args):
        """Keep the scope until the worker exits or its queued job is disarmed."""
        self._require_owner()
        try:
            return await async_run_library_job(self._hass, function, *args)
        except BaseException as err:
            # Record the outcome before caller cleanup can catch or replace
            # the exception. A failed or cancelled job may have had effects.
            if self._first_job_failure is None:
                self._first_job_failure = err
            raise

    def start_child(self, work):
        """Start a child that can use this scope and must settle before verification."""
        self._require_owner()
        if self._children is None:
            raise WriterBlocked("Primary write scope no longer accepts children")
        task = self._children.create_task(self._run_child(work))
        self._child_tasks.add(task)
        return task

    def _require_settled_outcomes(self):
        if self._first_job_failure is not None:
            raise WriterUncertain("A Primary writer job did not finish successfully") from self._first_job_failure
        # TaskGroup does not raise for child-only cancellation, including a
        # task cancelled before it could enter the scope.
        if any(task.cancelled() or task.cancelling() for task in self._child_tasks):
            raise WriterUncertain("A Primary writer child was cancelled")

    async def _run_child(self, work):
        owner = asyncio.current_task()
        self._owners.add(owner)
        try:
            return await work(self)
        finally:
            self._owners.remove(owner)


class PrimaryWriter:
    """Per-runtime common admission for bounded Primary writes."""

    def __init__(self, hass, entry, runtime, storage):
        self._hass = hass
        self._entry = entry
        self._runtime = runtime
        self._primary = runtime.primary
        self.storage = storage
        self._readers = set()
        self._reservations = set()
        self._preparing_reservations = set()

    def _require_current(self, *, require_fence=True):
        from .library_runtime import primary_paths

        entry, runtime, primary, hass = self._entry, self._runtime, self._primary, self._hass
        if (hass.is_stopping or runtime.retiring or primary is None or runtime.primary is not primary
                or entry.state is not ConfigEntryState.LOADED
                or library_entry(hass) is not entry or library_runtime(hass) is not runtime
                or getattr(entry, "runtime_data", None) is not runtime
                or runtime.role != ROLE_PRIMARY or entry.data.get(CONF_ROLE) != ROLE_PRIMARY
                or primary.inbox_coordination is None):
            raise WriterBlocked("Primary writer runtime is no longer current")
        paths = (primary.library_dir, primary.inbox_dir, primary.thumbs_dir, primary.export_dir)
        gate_path = str(self.storage.gate_path)
        if (paths != primary_paths(entry.options)
                or paths[:2] != (str(self.storage.library), str(self.storage.inbox))
                or (self.storage.export_dir is not None and paths[3] != str(self.storage.export_dir))
                or primary.db_path != str(self.storage.database)
                or hass.config.path(DB_DIR, DB_FILE) != primary.db_path
                or entry.options.get(CONF_INBOX_COORDINATION_DIR) != gate_path
                or primary.inbox_coordination.path != gate_path
                or primary.inbox_coordination._closing):
            raise WriterBlocked("Primary writer configuration changed")
        self.storage.require_enrollment(entry.options.get(ENROLLMENT_OPTION))
        if require_fence:
            gate.require_local_fence(hass)
            _require_continuity(hass, self.storage.enrollment)

    def require_verified_coverage(self):
        """Require the audited coverage version from the loaded enrollment."""
        self._require_current()
        if (self._primary.writer is not self
                or self.storage.coverage_version != VERIFIED_ARTWORK_COVERAGE_VERSION):
            raise WriterBlocked("Primary enrollment lacks verified artwork coverage")

    @contextmanager
    def _track_reader(self):
        """Keep shutdown waiting from before submission through descriptor release."""
        settled = asyncio.get_running_loop().create_future()
        self._readers.add(settled)
        try:
            yield
        finally:
            self._readers.remove(settled)
            settled.set_result(None)

    @asynccontextmanager
    async def async_read(self):
        """Take a shared lease first, then try the curator guard without waiting."""
        if _ACTIVE_PRIMARY.get() is self._hass:
            raise WriterReadBusy("Use the already-owned Primary scope")
        self.require_verified_coverage()
        with self._track_reader():
            async with self._async_read_owned() as lease:
                yield lease

    @asynccontextmanager
    async def _async_read_owned(self):
        try:
            self._require_not_reserved()
        except gate.CoordinationBlocked as err:
            raise WriterReadBusy("Primary reader gate is busy") from err
        errors = []
        try:
            with ExitStack() as stack:
                try:
                    descriptors = await async_run_library_job(
                        self._hass, lambda: self.storage._open_storage(stack, errors, cold=False, shared=True),
                    )
                except gate.CoordinationBlocked as err:
                    if err.reason == "busy":
                        raise WriterReadBusy("Primary reader gate is busy") from err
                    raise
                directory, lock, mount_id, initial, _, _ = descriptors
                counter, records, watch = await async_run_library_job(
                    self._hass, self.storage._admit_reader, (directory, lock, mount_id), errors,
                )
                if counter != initial:
                    raise WriterBlocked("Primary reader generation changed during admission")
                _observe_generation(self._hass, self.storage.enrollment, counter, records)
                lease = _ReadLease(self, stack, counter, watch)
                async with try_reader_curator(self._hass, lease.release) as admitted:
                    if not admitted:
                        raise WriterReadBusy("Primary curator guard is busy")
                    if lease.generation() is None:
                        raise WriterBlocked("Primary reader trust changed during admission")
                    token = _ACTIVE_PRIMARY.set(self._hass)
                    try:
                        yield lease
                    finally:
                        _ACTIVE_PRIMARY.reset(token)
        except BaseException as err:
            gate._attach_cleanup_errors(err, errors)
            raise
        finally:
            if errors:
                _invalidate_enrollment(self._hass, self.storage.enrollment)
        if errors:
            error = WriterBlocked("Primary reader descriptor cleanup failed")
            gate._attach_cleanup_errors(error, errors)
            raise error

    @staticmethod
    def _require_generation(expected, current):
        if expected is not None and expected != current:
            raise WriterGenerationChanged("The Primary mutation generation changed during import preparation")

    def _require_not_reserved(self):
        settled = _generation_history(self._hass).get(self.storage.enrollment)
        if settled is not None and settled[1] is _RESERVED_HOLD:
            raise gate.CoordinationBlocked("busy")

    async def async_check_ready(self, *, expected_generation=None):
        """Reject a busy or unreconciled gate before an import prepares AI work."""
        if _ACTIVE_PRIMARY.get() is self._hass:
            raise WriterBlocked("Use the already-owned Primary write scope")
        async with curator_lock(self._hass):
            self._require_current()
            self._require_not_reserved()
            errors = []
            with ExitStack() as stack:
                counter, records = await async_run_library_job(self._hass, self.storage._probe, stack, errors, False)
                self._require_current()
                _observe_generation(self._hass, self.storage.enrollment, counter, records)
            if errors:
                raise WriterBlocked("Primary writer probe descriptor cleanup failed")
            current = self.storage.enrollment, counter
            self._require_generation(expected_generation, current)
            return current

    async def async_commit(self, work, verify, *, expected_generation=None, preflight=None):
        """Advance before local effects; optional preflight must be read-only."""
        if _ACTIVE_PRIMARY.get() is self._hass:
            raise WriterBlocked("Use the already-owned Primary write scope")
        async with curator_lock(self._hass):
            self._require_current()
            async with self._async_storage(
                expected_generation=expected_generation, preflight=preflight,
            ) as (directory, lock, mount_id, previous, _):
                return await self._async_run_scope(work, verify, directory, lock, mount_id, previous + 1)

    @asynccontextmanager
    async def _async_storage(
        self, *, expected_state=gate.READY, expected_generation=None, preflight=None, receipt_only=False, recovering=False,
    ):
        if expected_state == gate.READY:
            self._require_not_reserved()
        errors = []
        admitted = None
        try:
            with ExitStack() as stack:
                # The stack owns any opened descriptors even if the executor
                # reports an error after the acquisition thread already started.
                drain = Drain()
                open_storage = self.storage._open_storage
                if receipt_only:
                    open_storage = partial(open_storage, receipt_only=True)
                directory, lock, mount_id, previous, database, database_dir = await drain.wait(
                    submit_library_job(
                        self._hass, lambda: open_storage(stack, errors, cold=False, expected_state=expected_state),
                    ),
                )
                drain.propagate()
                records = await drain.wait(submit_library_job(self._hass, self.storage._gate_records, directory))
                drain.propagate()
                if not recovering:
                    self._require_current(require_fence=not receipt_only)
                if expected_state == gate.READY:
                    _observe_generation(self._hass, self.storage.enrollment, previous, records)
                self._require_generation(expected_generation, (self.storage.enrollment, previous))
                if preflight is not None:
                    await drain.wait(submit_library_job(self._hass, preflight, stack, errors, database, database_dir))
                    drain.propagate()
                    self._require_current()
                admitted = previous, records
                yield directory, lock, mount_id, previous, database
        except BaseException as err:
            gate._attach_cleanup_errors(err, errors)
            raise
        finally:
            if not receipt_only and errors and admitted is not None and (
                expected_state == gate.CONSUMER_HOLD
                or _generation_history(self._hass).get(self.storage.enrollment) != admitted
            ):
                _invalidate_enrollment(self._hass, self.storage.enrollment)
        if errors:
            error = WriterUncertain("Primary writer published ready but descriptor cleanup failed")
            gate._attach_cleanup_errors(error, errors)
            raise error

    async def async_reserved_commit(self, validate, prepare, work, verify, *, handoff=None, recover=None, before_work=None):
        """Reserve a validated unit, prepare off-scope, then settle the same hold."""
        if _ACTIVE_PRIMARY.get() is self._hass:
            raise WriterBlocked("Use the already-owned Primary write scope")
        if recover is not None:
            with self._track_reservation():
                return await self._async_reserved_commit(validate, prepare, work, verify, handoff, recover, before_work)
        return await self._async_reserved_commit(validate, prepare, work, verify, handoff, None, before_work)

    @contextmanager
    def _track_reservation(self):
        settled = asyncio.get_running_loop().create_future()
        self._reservations.add(settled)
        try:
            yield
        finally:
            self._reservations.remove(settled)
            settled.set_result(None)

    async def _async_reserved_commit(self, validate, prepare, work, verify, handoff, recover, before_work):
        begun = False
        recovered = False
        finalization_drain = Drain()

        def credentials():
            return {
                value for key, value in self._entry.options.items()
                if isinstance(value, str) and value and any(label in key for label in ("key", "token", "secret", "password"))
            }

        original_credentials = credentials() if recover is not None else set()
        try:
            async with curator_lock(self._hass):
                self._require_current()
                async with self._async_storage() as (directory, lock, mount_id, previous, database):
                    if handoff is None:
                        plan = await async_run_library_job(self._hass, validate)
                    else:
                        plan = await async_run_library_job(
                            self._hass, handoff.publish_under_lease, directory, lock, mount_id, previous,
                        )
                    self._require_current()
                    counter = previous + 1
                    begun = True
                    hold_records = await self._async_run_scope(
                        None, None, directory, lock, mount_id, counter, reserve=True,
                        producer_records=handoff.producer_records if handoff is not None else None,
                    )
                    if handoff is not None:
                        await async_run_library_job(self._hass, handoff.validate_consumer, directory, mount_id, plan)
                    version = _record_version(os.fstat(database)) if recover is not None else None

            try:
                if recover is None:
                    prepared = await prepare(plan)
                else:
                    self._require_current()
                    preparation = asyncio.create_task(prepare(plan), name="Frame Curator reserved Inbox preparation")
                    self._preparing_reservations.add(preparation)
                    try:
                        prepared = await preparation
                    finally:
                        self._preparing_reservations.remove(preparation)
                async with curator_lock(self._hass):
                    self._require_current()
                    async with self._async_storage(expected_state=gate.CONSUMER_HOLD) as (directory, lock, mount_id, held, _):
                        if held != counter:
                            raise WriterUncertain("The durable Primary reservation changed")

                        if handoff is not None:
                            await async_run_library_job(self._hass, handoff.bind_commit, directory, mount_id, counter)
                        if before_work is not None:
                            before_work()
                        self._require_current()
                        recover = None
                        await self._async_run_scope(
                            lambda scope: work(scope, prepared), verify,
                            directory, lock, mount_id, counter, hold_records=hold_records,
                            finalization_drain=finalization_drain,
                        )
            except (Exception, asyncio.CancelledError) as err:
                if recover is None:
                    raise
                error_type = type(err).__name__
                recovery = asyncio.create_task(
                    self._async_recover_reservation(counter, hold_records, version, plan, recover, handoff, error_type),
                )
                await finalization_drain.wait(recovery)
                recovered = True
                _LOGGER.warning(
                    "Primary Inbox reservation released after preparation failed: %s: %s",
                    error_type, exception_message_for_log(err, original_credentials | credentials()),
                )
                if isinstance(err, asyncio.CancelledError):
                    raise
        except BaseException as err:
            if recovered:
                raise
            claimed = handoff is not None and handoff.claimed
            if begun or claimed:
                _invalidate_enrollment(self._hass, self.storage.enrollment)
            if isinstance(err, Exception):
                if begun or claimed:
                    if finalization_drain.cancelled is not None:
                        gate._attach_cleanup_errors(finalization_drain.cancelled, getattr(err, "cleanup_errors", ()))
                        finalization_drain.propagate()
                    raise WriterUncertain("Primary reservation could not settle; reconcile before retrying") from err
                if isinstance(err, gate.CoordinationBlocked):
                    raise WriterBlocked(str(err)) from err
                raise WriterBlocked("Primary reservation refused before effects") from err
            raise
        # Only a successful finalization and descriptor release can keep the
        # observed ready identities when the caller cancels.
        finalization_drain.propagate()
        return self.storage.enrollment, counter

    async def _async_recover_reservation(self, counter, hold_records, version, plan, recover, handoff, error_type):
        enrollment = self.storage.enrollment
        async with curator_lock(self._hass):
            gate.require_local_fence(self._hass)
            _require_continuity(self._hass, enrollment)
            async with self._async_storage(expected_state=gate.CONSUMER_HOLD, recovering=True) as (
                directory, lock, mount_id, held, database,
            ):
                if held != counter or _generation_history(self._hass).get(enrollment) != (counter, _RESERVED_HOLD):
                    raise WriterUncertain("The durable Primary reservation changed")

                def confirm():
                    if _record_version(os.fstat(database)) != version:
                        raise WriterUncertain("The Primary library database changed during reservation")
                    if handoff is not None:
                        handoff.bind_commit(directory, mount_id, counter)
                    recover(plan, error_type)

                try:
                    ready = await async_run_library_job(
                        self._hass, partial(self.storage._finish, before_ready=confirm),
                        directory, lock, mount_id, counter, hold_records,
                    )
                except Exception:
                    if not await async_run_library_job(self._hass, gate._fence, directory):
                        gate._UNFENCED_HA.add(self._hass)
                    raise
                _generation_history(self._hass)[enrollment] = counter, None
                _observe_generation(self._hass, enrollment, counter, ready)

    async def _async_run_scope(
        self, work, verify, directory, lock, mount_id, counter, *,
        hold_records=None, reserve=False, producer_records=None, finalization_drain=None,
    ):
        token = _ACTIVE_PRIMARY.set(self._hass)
        drain = finalization_drain if finalization_drain is not None else Drain()
        enrollment = self.storage.enrollment
        continuing = hold_records is not None
        try:
            if continuing:
                if (_generation_history(self._hass).get(enrollment) != (counter, _RESERVED_HOLD)
                         or await async_run_library_job(self._hass, self.storage._gate_records, directory) != hold_records):
                    raise WriterUncertain("The durable Primary reservation changed")
            else:
                begin = self.storage._begin
                if producer_records is not None:
                    begin = partial(begin, producer_records=producer_records)
                hold_records = await async_run_library_job(self._hass, begin, directory, counter)
                _observe_generation(self._hass, enrollment, counter)
            self._require_current()
            if reserve:
                _generation_history(self._hass)[enrollment] = counter, _RESERVED_HOLD
                return hold_records
            group = asyncio.TaskGroup()
            scope = WriteScope(self._hass, (self.storage.enrollment, counter), group)
            try:
                async with group:
                    result = await work(scope)
                scope._children = None
                scope._require_settled_outcomes()
                if await verify(scope) is not True:
                    raise WriterUncertain("Primary write did not pass local verification")
                scope._require_settled_outcomes()
            finally:
                scope._owners.clear()
            finish = self.storage._finish
            if scope._before_ready is not None:
                finish = partial(finish, before_ready=scope._before_ready)
            ready_records = await drain.wait(submit_library_job(
                self._hass, finish, directory, lock, mount_id, counter, hold_records,
            ))
            if continuing:
                _generation_history(self._hass)[enrollment] = counter, None
            _observe_generation(self._hass, enrollment, counter, ready_records)
        except BaseException as err:
            # A durable hold protects other participants. The local enrollment
            # remains invalid even if another participant later replaces it.
            _invalidate_enrollment(self._hass, self.storage.enrollment)
            try:
                fenced = await drain.wait(submit_library_job(self._hass, gate._fence, directory))
            except BaseException as fencing_error:
                err.add_note(f"Could not restore the Primary writer hold: {fencing_error}")
                fenced = False
            if not fenced:
                gate._UNFENCED_HA.add(self._hass)
            drain.propagate()
            if isinstance(err, Exception):
                raise WriterUncertain(
                    "Primary writer could not confirm safe completion; reconcile before retrying"
                ) from err
            raise
        finally:
            _ACTIVE_PRIMARY.reset(token)
        if finalization_drain is None:
            drain.propagate()
        return result

    async def async_shutdown(self, _event=None):
        """Mark the runtime retiring before draining admitted and pending work."""
        self._runtime.retiring = True

        async def drain():
            async with curator_lock(self._hass):
                pass
            if self._readers:
                await asyncio.gather(*self._readers)
            for task in self._preparing_reservations:
                task.cancel()
            if self._reservations:
                await asyncio.gather(*self._reservations)
            async with curator_lock(self._hass):
                enrollment = self.storage.enrollment
                settled = _generation_history(self._hass).get(enrollment)
                if settled is None or settled[1] in (None, _RESERVED_HOLD) or self.storage._active_counter is None:
                    return
                try:
                    gate.require_local_fence(self._hass)
                    await async_run_library_job(self._hass, self.storage._checkpoint, settled)
                except (OSError, ValueError, RuntimeError, ServiceValidationError) as err:
                    if self.storage._active_counter is None:
                        _LOGGER.warning(
                            "Primary restart checkpoint is durable; descriptor cleanup reported an error: %s", err,
                        )
                    else:
                        _invalidate_enrollment(self._hass, enrollment)
                        _LOGGER.warning("Primary restart checkpoint not certified: %s", err)

        await async_settle(asyncio.create_task(drain()))
