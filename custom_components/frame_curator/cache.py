"""The frame cache: library files this box needs, downloaded and verified.

Layout: full images directly under the root, previews under ``thumbs/420/``
and ``thumbs/960/`` as ``<name>.avif``.
A file appears under its final name only after its size (and sha256, when
known) check out: downloads go to ``<name>.<pid>.part`` in the same
directory and are moved into place with ``os.replace``.

Threading: call the synchronous file checks and maintenance from the
executor. ``path`` and ``thumb_path`` are pure. ``fetch`` and ``thumb``
are async and run their file I/O in worker threads.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from pathlib import Path
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from typing import Literal

from .async_settlement import async_settle
from .share_client import ShareClient, SourceError

_LOGGER = logging.getLogger(__name__)

CACHE_DIR = Path("/media/frameart_cache")
THUMB_DIR = CACHE_DIR / "thumbs"
_THUMBS = "thumbs"
_THUMB_EDGES = (420, 960)
_PART_SUFFIX = ".part"
_HASH_BLOCK = 1024 * 1024
# A preview is at most 960 px; anything near this is not a preview.
THUMB_MAX_BYTES = 2 * 1024 * 1024


def _check_name(name: str) -> str:
    """Reject anything that is not a plain file name we would create."""
    if (
        not name
        or name in (".", "..", _THUMBS)
        or name != os.path.basename(name)
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or name.endswith(_PART_SUFFIX)
    ):
        raise ValueError(f"unsafe cache name: {name!r}")
    return name


# Public name: views validate request names with the cache's own rule.
check_name = _check_name


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(_HASH_BLOCK):
            digest.update(block)
    return digest.hexdigest()


def _unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as err:
        _LOGGER.warning("Frame cache: cannot remove %s: %s", path.name, err)


def _cache_files(directory: Path) -> list[os.DirEntry]:
    """Regular files in ``directory`` that are not in-flight downloads."""
    try:
        with os.scandir(directory) as entries:
            return [
                entry
                for entry in entries
                if entry.is_file(follow_symlinks=False)
                and not entry.name.endswith(_PART_SUFFIX)
            ]
    except FileNotFoundError:
        return []


class FrameCache:
    """Verified on-disk cache of library images and thumbnails."""

    def __init__(
        self,
        root: Path,
        cap_bytes: int = 4 * 1024**3,
        thumb_cap_bytes: int = 400 * 1024**2,
        *,
        validate_storage=None,
    ) -> None:
        self.root = Path(root)
        self.thumb_dir = self.root / _THUMBS
        self.cap_bytes = cap_bytes
        self.thumb_cap_bytes = thumb_cap_bytes
        # Setup turns previews off when a size folder is the Library or the Inbox.
        self.previews = True
        # One download per (kind, name) at a time: concurrent requests for the
        # same thumbnail would otherwise share one ``.part`` path.
        self._locks: dict[tuple[str, str], list] = {}
        self._validate_storage = validate_storage
        self._downloads: set[asyncio.Task] = set()
        self._closed = False

    # -- paths --------------------------------------------------------------

    def path(self, name: str) -> Path:
        return self.root / _check_name(name)

    def thumb_path(self, name: str, edge: int = 420) -> Path:
        return self.thumb_dir / str(edge) / f"{_check_name(name)}.avif"

    def _thumb_dirs(self) -> tuple[Path, ...]:
        """The size folders, and the folder above them for files from earlier versions."""
        return (self.thumb_dir, *(self.thumb_dir / str(edge) for edge in _THUMB_EDGES))

    def has(self, name: str) -> bool:
        """Blocking: True when the full image is cached."""
        path = self.path(name)
        if self._validate_storage is not None:
            self._validate_storage(name)
        return path.is_file()

    def names(self) -> set[str]:
        """Blocking: names of every cached full image, from one directory listing."""
        if self._validate_storage is not None:
            self._validate_storage()
        return {entry.name for entry in _cache_files(self.root)}

    def sizes(self, wanted: list[str]) -> dict[str, int]:
        """Blocking: actual sizes of the cached files in the requested window."""
        names = set(wanted)
        if not names:
            return {}
        if self._validate_storage is not None:
            self._validate_storage()
        sizes = {}
        for entry in _cache_files(self.root):
            if entry.name in names:
                try:
                    sizes[entry.name] = entry.stat(follow_symlinks=False).st_size
                except FileNotFoundError:
                    continue
        return sizes

    def invalidate_changed(self, files: dict[str, tuple[int | None, str | None]]) -> set[str]:
        """Blocking: remove stale images and return names that could not be checked or removed.

        The changed names' previews go too: another photo may have the name now.
        """
        failed: set[str] = set()
        for name, (size, sha256) in files.items():
            try:
                path = self.path(name)
            except ValueError:
                continue
            if self._validate_storage is None and self.previews:
                for edge in _THUMB_EDGES:
                    _unlink(self.thumb_path(name, edge))
            if size is None and sha256 is None:
                continue
            try:
                if self._validate_storage is not None:
                    self._validate_storage(name)
                current = path.stat(follow_symlinks=False)
                if not S_ISREG(current.st_mode):
                    continue
                if (size is not None and current.st_size != size) or (
                    sha256 is not None and _sha256_file(path) != sha256.lower()
                ):
                    path.unlink()
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as err:
                failed.add(name)
                _LOGGER.warning("Frame cache: cannot invalidate %s (%s)", name, type(err).__name__)
        return failed

    def prepare(self) -> None:
        """Blocking: check write access and clean up parts from an earlier run."""
        if self._validate_storage is not None:
            self._validate_storage()
        self.root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.root, prefix=".write-check-", suffix=_PART_SUFFIX) as probe:
            probe.write(b"\0")
        self.sweep_parts()

    # -- downloads ----------------------------------------------------------

    async def fetch(
        self, client: ShareClient, name: str, size: int | None, sha256: str | None,
        *, max_bytes: int | None = None,
    ) -> int:
        """Cache a verified image atomically and return its size in bytes.

        ``max_bytes`` limits the transfer when the expected size is unknown.
        """
        final = self.path(name)
        if self._validate_storage is None:
            return await self._fetch(client, name, final, size, sha256, max_bytes)
        if self._closed:
            raise SourceError("Frame cache is closing")
        task = asyncio.create_task(self._fetch(client, name, final, size, sha256, max_bytes))
        self._downloads.add(task)
        try:
            return await async_settle(task)
        finally:
            self._downloads.discard(task)

    async def _fetch(self, client, name, final, size, sha256, max_bytes):
        async with self._lock("image", name):
            limit = size if size is not None else max_bytes
            return await self._verified_download(client, "image", name, final, size, sha256, limit)

    async def async_stop(self) -> None:
        """Reject new downloads and keep admitted ones owned through cleanup."""
        self._closed = True
        if self._downloads:
            await asyncio.gather(*self._downloads, return_exceptions=True)

    async def thumb(self, client: ShareClient, name: str, edge: int = 420) -> Path:
        """Return the cached preview of that size, fetching it on a miss."""
        if self._validate_storage is not None:
            raise SourceError("Enrolled Frames serve thumbnails from the source")
        if not self.previews:
            raise SourceError("The preview folder of the frame cache holds originals")
        final = self.thumb_path(name, edge)
        # The small one is the source's default size.
        size = {} if edge == 420 else {"width": edge}
        async with self._lock("thumb", f"{edge}/{name}"):
            if await asyncio.to_thread(_touch_if_present, final):
                return final
            await self._verified_download(client, "thumb", name, final, None, None, THUMB_MAX_BYTES, **size)
        await asyncio.to_thread(self._evict_thumbs, final)
        return final

    def _lock(self, kind: str, name: str) -> _NamedLock:
        return _NamedLock(self._locks, (kind, name))

    async def _verified_download(
        self,
        client: ShareClient,
        kind: Literal["image", "thumb"],
        name: str,
        final: Path,
        size: int | None,
        sha256: str | None,
        max_bytes: int | None,
        **options: int,
    ) -> int:
        part = final.with_name(f"{final.name}.{os.getpid()}{_PART_SUFFIX}")
        if self._validate_storage is not None:
            # Leave an unexpected path alone, including during error cleanup.
            await asyncio.to_thread(self._validate_storage, final.name, part.name)
        try:
            await asyncio.to_thread(final.parent.mkdir, parents=True, exist_ok=True)
            written = await client.download(kind, name, part, max_bytes=max_bytes, **options)
            await asyncio.to_thread(_verify_and_place, part, final, written, size, sha256)
            return written
        except BaseException:
            await _discard(part)
            raise

    # -- eviction -----------------------------------------------------------

    def evict(self, keep: list[str]) -> list[str]:
        """Blocking: remove cached images not in ``keep``; return removed names.

        ``keep`` is in priority order. If the remaining files still exceed
        ``cap_bytes``, files are removed from the end of ``keep`` (lowest
        priority first) until the cache fits, with a warning.
        In-flight ``.part`` files and thumbnails are never touched.
        """
        if self._validate_storage is not None:
            self._validate_storage()
        wanted = set(keep)
        removed: list[str] = []
        sizes: dict[str, int] = {}
        for entry in _cache_files(self.root):
            if entry.name in wanted:
                sizes[entry.name] = entry.stat(follow_symlinks=False).st_size
            else:
                _unlink(Path(entry.path))
                removed.append(entry.name)

        total = sum(sizes.values())
        if total <= self.cap_bytes:
            return removed

        dropped: list[str] = []
        for name in reversed(keep):
            if total <= self.cap_bytes:
                break
            if name in sizes:
                _unlink(self.root / name)
                total -= sizes.pop(name)
                removed.append(name)
                dropped.append(name)
        _LOGGER.warning(
            "Frame cache over its %d byte cap; dropped %d needed file(s) from the "
            "end of the window: %s",
            self.cap_bytes,
            len(dropped),
            ", ".join(dropped),
        )
        return removed

    def _evict_thumbs(self, protect: Path) -> list[str]:
        """Blocking: drop least-recently-used previews while over the cap."""
        entries = []
        for directory in self._thumb_dirs():
            for entry in _cache_files(directory):
                try:
                    entries.append((entry.stat(follow_symlinks=False), entry))
                except FileNotFoundError:
                    continue
        total = sum(stat.st_size for stat, _ in entries)
        removed: list[str] = []
        for stat, entry in sorted(entries, key=lambda item: item[0].st_mtime):
            if total <= self.thumb_cap_bytes:
                break
            if Path(entry.path) == protect:
                continue
            _unlink(Path(entry.path))
            total -= stat.st_size
            removed.append(entry.name)
        return removed

    def sweep_parts(self) -> None:
        """Blocking: remove stale ``.part`` files left by an earlier run."""
        directories = (self.root, *(self._thumb_dirs() if self.previews else ()))
        if self._validate_storage is not None:
            self._validate_storage()
            directories = (self.root,)
        for directory in directories:
            try:
                with os.scandir(directory) as entries:
                    stale = [
                        Path(entry.path)
                        for entry in entries
                        if entry.name.endswith(_PART_SUFFIX)
                        and entry.is_file(follow_symlinks=False)
                    ]
            except FileNotFoundError:
                continue
            for path in stale:
                _unlink(path)


def _touch_if_present(path: Path) -> bool:
    try:
        os.utime(path)
    except FileNotFoundError:
        return False
    return True


def _verify_and_place(
    part: Path, final: Path, written: int, size: int | None, sha256: str | None
) -> None:
    actual = part.stat().st_size
    if actual != written or (size is not None and actual != size):
        raise SourceError(
            f"{final.name}: size mismatch (expected {size}, got {actual})"
        )
    if sha256 is not None and _sha256_file(part) != sha256.lower():
        raise SourceError(f"{final.name}: sha256 mismatch")
    os.replace(part, final)


async def _discard(part: Path) -> None:
    try:
        await asyncio.to_thread(part.unlink, missing_ok=True)
    except BaseException:  # noqa: BLE001 - cancelled again, or unlink failed
        # Last resort on the loop: a single unlink is cheap.
        _unlink(part)


class _NamedLock:
    """Per-key asyncio lock; the table entry lives while anyone uses it."""

    def __init__(self, table: dict[tuple[str, str], list], key: tuple[str, str]) -> None:
        self._table = table
        self._key = key

    async def __aenter__(self) -> None:
        slot = self._table.setdefault(self._key, [asyncio.Lock(), 0])
        slot[1] += 1
        try:
            await slot[0].acquire()
        except BaseException:
            self._release_slot(slot)
            raise

    async def __aexit__(self, *exc: object) -> None:
        slot = self._table[self._key]
        slot[0].release()
        self._release_slot(slot)

    def _release_slot(self, slot: list) -> None:
        slot[1] -= 1
        if slot[1] == 0:
            del self._table[self._key]
