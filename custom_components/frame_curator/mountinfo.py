"""Look up the Linux filesystem type for the Shared Inbox gate."""


def _mount_records(mounts):
    for line in mounts:
        prefix, separator, filesystem = line.partition(b" - ")
        mount_id, _, _, _, _, _, *_ = prefix.split(b" ", 6)
        if not separator or not filesystem:
            raise ValueError("Invalid Linux mount record")
        yield mount_id, filesystem.partition(b" ")[0]


def mount_filesystem(mount_id):
    """Find one filesystem without building a table or decoding paths."""
    expected = mount_id.encode("ascii")
    with open("/proc/self/mountinfo", "rb") as mounts:
        for record_id, filesystem in _mount_records(mounts):
            if record_id == expected:
                return filesystem
    return None


def paths_overlap(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)
