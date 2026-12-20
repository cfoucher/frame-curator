"""Linux mount table paths for output isolation checks."""

import os
import re
from pathlib import Path


def _mount_path(field):
    unescaped = re.sub(rb"\\([0-7]{3})", lambda match: bytes((int(match[1], 8),)), field)
    return Path(os.fsdecode(unescaped))


def _mount_records(mounts):
    for line in mounts:
        prefix, separator, filesystem = line.partition(b" - ")
        mount_id, _, device, root, mountpoint, options, *_ = prefix.split(b" ", 6)
        if not separator or not filesystem:
            raise ValueError("Invalid Linux mount record")
        yield mount_id, device, root, mountpoint, filesystem.partition(b" ")[0], options


def _find_mount(mount_id):
    expected = mount_id.encode("ascii")
    with open("/proc/self/mountinfo", "rb") as mounts:
        for record in _mount_records(mounts):
            if record[0] == expected:
                return record
    return None


def mount_filesystem(mount_id):
    """Find one filesystem without building a table or decoding paths."""
    record = _find_mount(mount_id)
    return record[4] if record is not None else None


def mount_root(mount_id):
    """Read the selected mount's root without building a table."""
    record = _find_mount(mount_id)
    return _mount_path(record[2]) if record is not None else None


def mount_views(*, writable_only=False):
    """Read mount views and optionally omit read-only mounts."""
    with open("/proc/self/mountinfo", "rb") as mounts:
        return {
            mount_id.decode("ascii"): (device, _mount_path(root), _mount_path(mountpoint))
            for mount_id, device, root, mountpoint, _, options in _mount_records(mounts)
            if not writable_only or b"rw" in options.split(b",")
        }


def backing_path(views, mount_id, path):
    device, root, mountpoint = views[mount_id]
    return device, root / path.relative_to(mountpoint)


def paths_overlap(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


def alternate_mount_overlaps(views, mount_id, path, protected):
    """Check whether another view exposes any part of the path under a protected path."""
    device, backing = backing_path(views, mount_id, path)
    for other_id, (other_device, root, alias) in views.items():
        if other_id == mount_id or other_device != device or not paths_overlap(backing, root):
            continue
        if backing.is_relative_to(root):
            alias /= backing.relative_to(root)
        if any(paths_overlap(alias, directory) for directory in protected):
            return True
    return False
