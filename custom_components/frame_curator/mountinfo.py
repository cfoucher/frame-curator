"""Look up the Linux filesystem type for the Shared Inbox gate."""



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


def paths_overlap(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)
