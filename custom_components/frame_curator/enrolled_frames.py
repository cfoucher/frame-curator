"""Local Frame outputs admitted separately from authoritative Primary writes."""

import os
import re
import stat
from contextlib import ExitStack
from pathlib import Path

from homeassistant.exceptions import ConfigEntryError

from . import inbox_coordination as gate
from . import roles
from .const import CONF_ADOPT_FRAME_DB, CONF_ADOPTED
from .database import entry_database_path
from .migration import CONF_MIGRATE_FRAME_DATA, CONF_PENDING_LIBRARY
from .mountinfo import mount_root, mount_views
from .primary_writer import WriterBlocked, _absolute_path, enrolled_writes_required
from .saved_rotations import STORAGE_KEY

FRAME_RUNTIME_OPTION = "enrolled_frame_runtime"
_SIDECARS = ("", "-journal", "-wal", "-shm")


def frame_storage_for(runtime):
    """Return the admitted local storage capability, if this runtime owns one."""
    storage = getattr(runtime, "frame_storage", None)
    return storage if isinstance(storage, FrameStorage) else None


def frame_library_available(hass):
    """Keep legacy discovery behavior; require successful admission in enrolled mode."""
    if not enrolled_writes_required(hass):
        return roles.library_entry(hass) is not None
    runtime = roles.library_runtime(hass)
    return (
        frame_storage_for(runtime) is not None
        and not runtime.retiring and not hass.is_stopping
    )


def refuse_migration(entry):
    """Do not import from, seed from, or consume a migration marker on Primary."""
    if (
        entry.version < 4
        or entry.data.get(CONF_PENDING_LIBRARY) is not None
        or entry.data.get(CONF_MIGRATE_FRAME_DATA)
        or (entry.data.get(CONF_ADOPT_FRAME_DB) and not entry.data.get(CONF_ADOPTED))
    ):
        raise ConfigEntryError("Frame migration requires offline maintenance before writer enrollment")


class FrameStorage:
    """Validate fixed output names and pin their directories before any write.

    The HA user owns these directories. Other processes with that identity and
    mount administrators must leave them alone until HA is stopped.
    """

    def __init__(self, primary, replica_path, cache_root, store_dir, thumbs):
        self.primary = primary
        self.replica = _absolute_path(replica_path)
        self.cache = _absolute_path(cache_root)
        self.store = _absolute_path(store_dir) / STORAGE_KEY
        self._protected = (
            primary.gate_path, primary.continuity_dir, primary.library, primary.inbox,
            _absolute_path(thumbs), *primary.recovery_outputs,
        )
        self._pins = {}

    @staticmethod
    def _directory(path, stack, errors):
        fd = gate._open_directory(path, stack, errors)
        mount = gate._require_local_mount(fd)
        info = os.fstat(fd)
        # A bind of a subdirectory can put an output inside a protected tree
        # without either pathname being an ancestor of the other.
        if mount_root(mount) != Path("/"):
            raise WriterBlocked("Frame output directory uses a bind mount")
        return fd, (mount, info.st_dev, info.st_ino)

    @staticmethod
    def _file(directory, mount, name, *, unused_thumb_dir=False):
        # O_PATH inspects links and special files without opening a device,
        # blocking on a pipe, or following a symlink.
        try:
            fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=directory)
        except FileNotFoundError:
            return
        try:
            info = os.fstat(fd)
            valid_type = stat.S_ISDIR(info.st_mode) if unused_thumb_dir else (
                stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            )
            if (
                not valid_type
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o022
                or gate._mount_id(fd) != mount
            ):
                raise WriterBlocked("Frame output has an unsafe file or sidecar")
        finally:
            os.close(fd)

    @staticmethod
    def _protected_ancestor(path, stack, errors):
        """Inspect the original components, even if the configured leaf is absent."""
        while True:
            try:
                return gate._open_directory(path, stack, errors, private=False)
            except FileNotFoundError:
                path = path.parent
            except OSError as err:
                raise WriterBlocked("Frame protected directory has an unsafe path component") from err

    def _check(self, parent, names, *, sqlite=False, scan=False, cold=False):
        errors = []
        try:
            with ExitStack() as stack:
                directory, pin = self._directory(parent, stack, errors)
                if self._pins[parent] != pin:
                    raise WriterBlocked("Frame output directory identity changed")
                if scan:
                    names = os.listdir(directory)
                for name in names:
                    for suffix in _SIDECARS if sqlite else ("",):
                        self._file(
                            directory, pin[0], name + suffix,
                            unused_thumb_dir=scan and name == "thumbs",
                        )
                    if cold:
                        self._require_cold_database(directory, name)
        except (OSError, ValueError, gate.CoordinationBlocked) as err:
            raise WriterBlocked("Frame output path unavailable") from err
        if errors:
            raise WriterBlocked("Frame output descriptor cleanup failed")

    @staticmethod
    def _require_cold_database(directory, name):
        for suffix in _SIDECARS[1:]:
            try:
                os.stat(name + suffix, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise WriterBlocked("Frame database requires offline SQLite recovery")
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return
        try:
            if os.pread(fd, 2, 18) != b"\x01\x01":
                raise WriterBlocked("Frame database requires offline SQLite recovery")
        finally:
            os.close(fd)

    def probe(self):
        """Only inspect descriptors. Do not open a SQLite database or HA Store."""
        with open("/proc/self/status", encoding="ascii", errors="surrogateescape") as status:
            umask = next((line.split()[1] for line in status if line.startswith("Umask:")), "0")
        if int(umask, 8) & 0o022 != 0o022:
            raise WriterBlocked("Enrolled Frame outputs require a process umask that masks group and other writes")
        database_dir = self.primary.database.parent
        if self.replica.parent != database_dir or self.replica == self.primary.database:
            raise WriterBlocked("Frame replica must have a separate name in the Primary DB directory")
        outputs = (database_dir, self.cache, self.store.parent)
        errors = []
        try:
            with ExitStack() as stack:
                protected = [self._protected_ancestor(path, stack, errors) for path in self._protected]
                writable_views = mount_views(writable_only=True)
                for index, output in enumerate(outputs):
                    for other in (*outputs[:index], *self._protected):
                        if output.is_relative_to(other) or other.is_relative_to(output):
                            raise WriterBlocked("Frame output overlaps protected storage")
                    fd, pin = self._directory(output, stack, errors)
                    if output == database_dir:
                        self.primary._require_pin(fd, "database_dir")
                    # Reject a second view of this device, including full-root
                    # bind mounts. A lexical comparison cannot reason about it.
                    device = f"{os.major(pin[1])}:{os.minor(pin[1])}".encode("ascii")
                    if any(
                        other_mount != pin[0] and other_device == device
                        for other_mount, (other_device, _, _) in writable_views.items()
                    ):
                        raise WriterBlocked("Frame output device has an untracked mount alias")
                    for protected_fd in protected:
                        # A protected read-only bind can still name a writable output.
                        if os.fstat(protected_fd).st_dev == pin[1] and gate._mount_id(protected_fd) != pin[0]:
                            raise WriterBlocked("Frame output aliases a protected mount")
                    self._pins[output] = pin
        except (OSError, ValueError, gate.CoordinationBlocked) as err:
            raise WriterBlocked("Frame output directories unavailable") from err
        if errors:
            raise WriterBlocked("Frame output descriptor cleanup failed")
        self._check(self.replica.parent, (self.replica.name,), sqlite=True, cold=True)
        self.validate_cache()
        self.validate_store()

    def validate_replica(self):
        self._check(self.replica.parent, (self.replica.name,), sqlite=True)

    def validate_cache(self, *names):
        self._check(self.cache, names, scan=not names)

    def validate_store(self):
        self._check(self.store.parent, (self.store.name,))

    def frame_path(self, hass, entry_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", entry_id):
            raise WriterBlocked("Invalid Frame storage identity")
        path = Path(entry_database_path(hass, entry_id))
        self.validate_frame(path, cold=True)
        return str(path)

    def validate_frame(self, path, *, cold=False):
        path = _absolute_path(path)
        database = self.primary.database
        if (
            path.parent != database.parent
            or path.suffix != database.suffix
            or not re.fullmatch(re.escape(database.stem) + r"_[A-Za-z0-9_-]+", path.stem)
        ):
            raise WriterBlocked("Frame output is not an isolated Frame database")
        self._check(path.parent, (path.name,), sqlite=True, cold=cold)
