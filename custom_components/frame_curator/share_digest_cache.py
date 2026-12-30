"""Per-runtime proofs for a pinned ext4 Primary with enrolled publishers."""

import asyncio
import os
from contextlib import nullcontext
from dataclasses import dataclass
from typing import BinaryIO

from .file_access import same_file_version
from .inbox_coordination import CoordinationBlocked
from .library_db import metadata_connection
from .primary_metadata import MediaChanged, open_media_file, read_media_row
from .primary_writer import WriterBlocked
from .thumbs import _file_sha256

MAX_PROOFS = 384

def _prepare_hash(media, source=None):
    with (nullcontext(source) if source is not None else open_media_file(media.path, media.mount_id)) as file:
        if not same_file_version(media.version, os.fstat(file.fileno())):
            return None
        digest = _file_sha256(file)
        if not same_file_version(media.version, os.fstat(file.fileno())):
            return None
    return digest if media.matches_file() else None


def verified_media_digest(media, source=None):
    """Prove the row's stored digest describes this exact source version."""
    expected = media.row["sha256"]
    if expected:
        try:
            if _prepare_hash(media, source) == expected:
                return expected
        except (OSError, ValueError, CoordinationBlocked):
            pass
    return None





def known_digests(conn):
    return dict(conn.execute("SELECT name, sha256 FROM local_art WHERE name IS NOT NULL AND sha256 IS NOT NULL"))


def _version(info):
    # Reading the source changes atime. It is not a content version.
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_uid,
        info.st_gid, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    )


def _stamp(media):
    row = media.row
    return (
        media.epoch, media.mount_id, media.path, _version(media.version),
        row["rowid"], row["revision"], row["sha256"],
    )


@dataclass
class DigestProof:
    stamp: tuple
    file: BinaryIO

    def matches(self, media):
        return self.stamp == _stamp(media) and self.stamp[3] == _version(os.fstat(self.file.fileno()))


def close_proofs(proofs):
    first_error = None
    while proofs:
        _, proof = proofs.popitem()
        try:
            proof.file.close()
        except BaseException as err:
            if first_error is None:
                first_error = err
            else:
                first_error.add_note(f"Additional Share proof close failure: {err!r}")
    if first_error is not None:
        raise first_error


class LibraryDigestCache:
    """Own bounded, pinned evidence within a single observed publication."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.proofs = {}
        self.publication = None
        self.closed = False
        self.authority = 0

    def observe_publication(self, token, epoch):
        if self.closed:
            raise WriterBlocked("Primary Share proof cache retired")
        publication = token, epoch
        if self.publication != publication:
            self.clear()
            self.publication = publication

    def clear(self):
        self.publication = None
        close_proofs(self.proofs)

    def revoke_authority(self):
        """Invalidate immediately and defer descriptor cleanup for an active worker."""
        self.authority += 1
        if not self.lock.locked():
            self.clear()

    async def async_close(self):
        async with self.lock:
            self.closed = True
            self.clear()

    def keep_confirmed(self, confirmed, staged):
        for name in self.proofs.keys() - confirmed.keys():
            self.proofs.pop(name).file.close()
        for name in staged.keys() & confirmed.keys():
            self.proofs[name] = staged.pop(name)


def prepare_library_digests(primary, epoch, cache, staged):
    """Read and hash off-gate. A newly hashed descriptor stays pinned."""
    with metadata_connection(primary.db_path) as conn:
        known = known_digests(conn)
    for name in cache.proofs.keys() - known.keys():
        cache.proofs.pop(name).file.close()
    proven = {}
    for name, digest in known.items():
        try:
            media = read_media_row(primary, name)
        except MediaChanged:
            media = None
        previous = cache.proofs.get(name)
        if media is None or media.epoch != epoch or media.row["sha256"] != digest:
            if previous is not None:
                cache.proofs.pop(name).file.close()
            continue
        if previous is not None:
            if previous.matches(media):
                proven[name] = media
                continue
            cache.proofs.pop(name).file.close()
        if len(cache.proofs) + len(staged) >= MAX_PROOFS:
            if verified_media_digest(media) == digest:
                proven[name] = media
            continue
        try:
            file = open_media_file(media.path, media.mount_id)
        except (OSError, ValueError, CoordinationBlocked):
            continue
        keep = False
        try:
            candidate = DigestProof(_stamp(media), file)
            if candidate.matches(media) and verified_media_digest(media, file) == digest and candidate.matches(media):
                staged[name] = candidate
                keep = True
                proven[name] = media
        finally:
            if not keep:
                file.close()
    return proven
