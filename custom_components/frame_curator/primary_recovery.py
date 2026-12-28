"""Exports and isolated restore checks for an enrolled Primary."""

import os
import secrets
import sqlite3
import stat
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from . import export, library_db
from . import inbox_coordination as gate
from .library_guard import async_run_library_job, curator_lock
from .mountinfo import alternate_mount_overlaps, mount_views, paths_overlap
from .primary_writer import WriterBlocked, _read_rollback_database

_SQLITE_SUFFIXES = ("-journal", "-wal", "-shm")


def _require_isolated_mount(path, mount_id, protected):
    """Reject alternate mounts that expose output inside protected paths."""
    try:
        aliased = alternate_mount_overlaps(mount_views(), mount_id, path, protected)
    except (KeyError, ValueError) as err:
        raise WriterBlocked("Recovery directory mount is unavailable") from err
    if aliased:
        raise WriterBlocked("Recovery directory is not isolated from an alternate mount")


class _Output:
    """A private pinned directory and its descriptor-relative file operations."""

    def __init__(self, storage, kind, stack, errors):
        if not storage.has_recovery_pin(kind):
            raise WriterBlocked(f"Recovery requires a pinned {kind}; provision it during offline maintenance")
        self.path = path = getattr(storage, kind)
        other = storage.restore_check_dir if kind == "export_dir" else storage.export_dir
        protected = (storage.gate_path, storage.continuity_dir, *storage.excluded)
        if other is not None:
            protected = (*protected, other)
        protected = (*protected, *(root.resolve() for root in protected))
        if path is None or any(paths_overlap(path, root) for root in protected):
            raise WriterBlocked("Recovery directory must be isolated from Library, Inbox, gate, databases and other output")
        try:
            storage.require_mount_namespace()
            self.fd = gate._open_directory(path, stack, errors)
            storage._require_pin(self.fd, kind)
            if stat.S_IMODE(os.fstat(self.fd).st_mode) != 0o700:
                raise WriterBlocked("Recovery directory must have private mode 0700")
            self.mount_id = gate._mount_id(self.fd)
            _require_isolated_mount(path, self.mount_id, protected)
        except (OSError, gate.CoordinationBlocked) as err:
            raise WriterBlocked(f"Recovery directory {kind} is unsafe or unavailable") from err

    @contextmanager
    def _file(self, path):
        fd = os.open(path.name, os.O_PATH | os.O_NOFOLLOW, dir_fd=self.fd)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or info.st_mode & 0o022 or gate._mount_id(fd) != self.mount_id
            ):
                raise WriterBlocked(f"Recovery file {path.name} is unsafe or aliases another path")
            yield Path(f"/proc/self/fd/{fd}")
        finally:
            os.close(fd)

    def check_existing(self, path):
        """An existing overwrite candidate must be a regular file on our mount."""
        try:
            with self._file(path):
                return True
        except FileNotFoundError:
            return False

    def read(self, path, read):
        """Read the pinned file and use its original name in validation errors."""
        with self._file(path) as descriptor:
            return read(descriptor, display_name=path.name)

    def baseline_counts(self, path):
        try:
            return self.read(path, export._baseline_counts)
        except FileNotFoundError:
            return None

    def require_unused(self, target):
        for suffix in ("", ".part", *_SQLITE_SUFFIXES, *(".part" + s for s in _SQLITE_SUFFIXES)):
            name = target.name + suffix
            try:
                os.stat(name, dir_fd=self.fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise WriterBlocked(f"Restore check output {name} already exists; choose a new .db name")

    def write(self, path, payload, *, replace=True):
        temporary = f".recovery-{secrets.token_hex(16)}"
        fd = os.open(temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
        cleanup = True
        try:
            with os.fdopen(fd, "w+b") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
                output.seek(0)
                if output.read() != payload:
                    raise OSError(f"Recovery staging for {path.name} failed readback")
            if replace:
                self.check_existing(path)
                os.replace(temporary, path.name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
                cleanup = False
            else:
                os.link(temporary, path.name, src_dir_fd=self.fd, dst_dir_fd=self.fd, follow_symlinks=False)
        finally:
            if cleanup:
                try:
                    os.unlink(temporary, dir_fd=self.fd)
                except FileNotFoundError:
                    pass
        os.fsync(self.fd)

    def verify(self, path, payload):
        with self._file(path) as descriptor:
            if descriptor.read_bytes() != payload:
                raise OSError(f"Recovery output {path.name} failed readback")


async def async_export_enrolled(writer, now, accept_shrink):
    """Export from one coherent Primary state with an exclusive, settled lease."""
    storage = writer.storage
    if not storage.has_recovery_pin("export_dir"):
        raise WriterBlocked("Library export requires a pinned export_dir; provision it during offline maintenance")
    output = snapshot = payload = None
    dated = now.strftime("library-%Y%m%d.json")
    suspect = now.strftime("library-suspect-%Y%m%d%H%M%S.json")
    written = {}

    def preflight(stack, errors, database, database_dir):
        nonlocal output, snapshot, payload, suspect
        output = _Output(storage, "export_dir", stack, errors)
        output.check_existing(output.path / export.EXPORT_FILE)
        try:
            output.baseline_counts(output.path / dated)
        except export._BaselineUnreadable as err:
            if isinstance(err.__cause__, export._LegacyExportFormatError):
                raise WriterBlocked(str(err)) from err
            raise WriterBlocked("The dated export is unreadable; inspect it during offline maintenance") from err
        if output.check_existing(output.path / suspect):
            suspect = f"{suspect.removesuffix('.json')}-{secrets.token_hex(8)}.json"
        with _read_rollback_database(database, database_dir, storage.database.name) as conn:
            snapshot = export._snapshot_connection(conn)
        payload = export._prepare_export(snapshot, now)

    def write(path, payload):
        output.write(path, payload, replace=path.name != suspect)
        written[path] = payload

    def publish():
        try:
            return export._write_exports(
                output.path, snapshot, now, accept_shrink,
                baseline_counts=output.baseline_counts, existing_counts=output.baseline_counts,
                write_atomic=write, prune=None, suspect_name=suspect, prepared_payload=payload,
            )
        except (export.ExportShrunk, export.ExportUnreadable) as err:
            # Report the policy refusal only after the suspect copy passes
            # readback and the commit publishes ready.
            return err

    def verify():
        errors = []
        with ExitStack() as stack:
            current = _Output(storage, "export_dir", stack, errors)
            for path, payload in written.items():
                current.verify(path, payload)
        return bool(written) and not errors

    async def work(scope):
        return await scope.async_run_job(publish)

    async def confirm(scope):
        return await scope.async_run_job(verify)

    result = await writer.async_commit(work, confirm, preflight=preflight)
    if isinstance(result, Exception):
        raise result
    return result


def _restore_check(storage, source, target):
    errors = []
    with ExitStack() as stack:
        output = _Output(storage, "restore_check_dir", stack, errors)
        target = output.path / export.RESTORE_CHECK_FILE if target is None else Path(target)
        if target.parent != output.path or target.suffix != ".db":
            raise WriterBlocked("Restore check target must be a new .db file in the isolated pinned restore_check_dir")
        output.require_unused(target)
        source = Path(source) if source is not None else storage.export_dir / export.EXPORT_FILE
        if source.parent == output.path:
            source_dir = output
        elif source.parent == storage.export_dir:
            source_dir = _Output(storage, "export_dir", stack, errors)
        else:
            raise WriterBlocked("Restore source must be in a pinned export or restore check directory")
        if source.suffix != ".json":
            raise WriterBlocked("Restore source must be a .json export")
        rows = source_dir.read(source, export.read_restore_rows)
        with closing(sqlite3.connect(":memory:")) as conn:
            with conn:
                library_db.ensure_library_schema(conn)
                export._fill(conn, rows, str(storage.library))
            payload = conn.serialize()
        output.require_unused(target)
        output.write(target, payload, replace=False)
        current = _Output(storage, "restore_check_dir", stack, errors)
        current.verify(target, payload)

        with current._file(target) as descriptor, closing(
            sqlite3.connect(f"file:{descriptor}?mode=ro&immutable=1", uri=True)
        ) as conn:
            checked_rows = export._snapshot_connection(conn)["rows"]
        result = export._restore_result(rows, checked_rows)
    if errors:
        raise OSError("Restore check could not close its storage descriptors")
    return result


async def async_restore_check(hass, writer, source, target):
    """Settle before unload; an isolated check needs no external gate."""
    async with curator_lock(hass):
        writer._require_current(require_fence=False)
        return await async_run_library_job(hass, _restore_check, writer.storage, source, target)
