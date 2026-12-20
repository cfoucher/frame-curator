"""Descriptor-relative storage for disposable enrolled thumbnails."""

import os
import secrets
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import inbox_coordination as gate
from .mountinfo import alternate_mount_overlaps, backing_path, mount_views, paths_overlap

MAX_THUMB_BYTES = 1024 * 1024


def _unowned_backing_path(path, views, stack, errors):
    """Map an optional output even when it lacks its final directories."""
    parent = path
    while True:
        try:
            parent.stat()
        except FileNotFoundError:
            parent = parent.parent
        else:
            break
    fd = gate._open_directory(parent, stack, errors, private=False)
    device, backing = backing_path(views, gate._mount_id(fd), parent)
    return device, backing / path.relative_to(parent)


@contextmanager
def thumbnail_directory(primary):
    """Open a provisioned private cache, with no physical overlap or symlinks."""
    storage = primary.writer.storage
    target = Path(primary.thumbs_dir)
    protected = (storage.gate_path, storage.library, storage.inbox, storage.database.parent, storage.continuity_dir)
    remaining = list(storage.excluded)
    try:
        remaining.remove(target)
    except ValueError as err:
        raise OSError("Thumbnail storage was not part of enrollment") from err
    other_outputs = tuple(root.resolve() for root in (*remaining, *storage.recovery_outputs) if root not in protected)
    all_protected = (*protected, *other_outputs)
    if target.anchor != "/" or ".." in target.parts or any(paths_overlap(target, root) for root in all_protected):
        raise OSError("Thumbnail storage overlaps a protected path")
    errors = []
    with ExitStack() as stack:
        try:
            fd = gate._open_directory(target, stack, errors)
            mount_id = gate._require_local_mount(fd)
            views = mount_views()
            if alternate_mount_overlaps(views, mount_id, target, all_protected):
                raise OSError("Thumbnail storage has an alternate mount under a protected path")
            device, backing = backing_path(views, mount_id, target)
            pins = ("gate", "library", "inbox", "database_dir", "continuity")
            for root, pin in zip(protected, pins, strict=True):
                protected_fd = gate._open_directory(root, stack, errors, private=False)
                storage._require_pin(protected_fd, pin)
                other_device, other = backing_path(views, gate._mount_id(protected_fd), root)
                if other_device == device and paths_overlap(other, backing):
                    raise OSError("Thumbnail storage aliases a protected path")
            for path in other_outputs:
                other_device, other = _unowned_backing_path(path, views, stack, errors)
                if other_device == device and paths_overlap(other, backing):
                    raise OSError("Thumbnail storage aliases an output path")
        except (ValueError, KeyError, gate.CoordinationBlocked) as err:
            raise OSError("Thumbnail storage is unavailable") from err
        yield fd
    if errors:
        raise OSError("Thumbnail storage could not close its descriptors")


def directory_key(fd):
    info = os.fstat(fd)
    return (gate._mount_id(fd), info.st_dev, info.st_ino)


def read_thumbnail(fd, name):
    # Closing an ordinary descriptor for a rejected DB hardlink would drop
    # POSIX locks held by SQLite elsewhere in this process.
    entry = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
    try:
        info = os.fstat(entry)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or gate._mount_id(entry) != gate._mount_id(fd):
            raise OSError("Thumbnail storage contains an aliased file")
        # Read the pinned inode. A change to the name cannot redirect this open.
        with open(f"/proc/self/fd/{entry}", "rb") as file:
            data = file.read(MAX_THUMB_BYTES + 1)
    finally:
        os.close(entry)
    if not data or len(data) > MAX_THUMB_BYTES:
        raise OSError("Thumbnail storage contains an invalid file")
    return data


def publish_thumbnail(fd, name, data):
    """Publish without following or overwriting an existing name."""
    temporary = f".thumb-{secrets.token_hex(16)}.part"
    raw = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(raw, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    finally:
        os.unlink(temporary, dir_fd=fd)
    os.fsync(fd)
