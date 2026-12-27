"""Curator module for AI-based image processing and organization.

This module handles:
1. Scanning the inbox folder.
2. Analyzing images using the configured AI provider.
3. Saving metadata (tags) to the local database.
4. Moving processed files to the library folder.
"""

import asyncio
import errno
import hashlib
import logging
import os
import sqlite3
import stat
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import cache, partial
from io import BytesIO
from math import isqrt
from pathlib import Path
from tempfile import mkdtemp

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir

from . import library_db
from .ai import (
    DEFAULT_MAX_IMAGE_BYTES,
    DEFAULT_MAX_IMAGE_DIMENSION,
    DEFAULT_MAX_IMAGE_PIXELS,
    AIProviderSpec,
    AnalysisFailures,
    async_analyze_tags,
    create_analyzer,
    downscale_for_focus,
    get_provider_spec,
)
from .api import LocalArtConflictError, SamsungFrameClient
from .async_settlement import async_executor_job
from .const import (
    AI_PROVIDER_NONE,
    BULK_DELETE_MAX_FRACTION,
    BULK_DELETE_MAX_ROWS,
    CONF_AI_MODEL,
    CONF_AI_PROVIDER,
    CONF_INBOX_COORDINATION_DIR,
    CONF_INBOX_DIR,
    CONF_LIBRARY_DIR,
    CONF_ROLE,
    DEFAULT_INBOX_DIR,
    DEFAULT_LIBRARY_DIR,
    DOMAIN,
    ROLE_PRIMARY,
)
from .file_access import (
    LIBRARY_IMAGE_SUFFIXES,
    NO_IMAGES_REASON,
    UnsafeLocalPathError,
    ensure_allowed_local_path,
    has_exact_entry_name,
    is_library_image,
    library_folders_overlap,
    library_unreadable_reason,
    open_regular_local_file,
    same_file_identity_and_attributes,
    same_file_version,
)
from .image_access import MAX_LIBRARY_IMAGE_PIXELS, UnsafeImageError, display_dimensions, open_image
from .inbox_coordination import ConsumerEffects, CoordinationBlocked, FinalizationError, require_local_fence
from .library_guard import async_run_library_job, async_wait_for_library_job
from .library_guard import curator_lock as _curator_lock
from .primary_metadata import async_commit_row, metadata_connection, read_media_row
from .primary_writer import WriterBlocked, WriterUncertain, enrolled_writes_required, refuse_uncovered_write
from .roles import library_entry, library_runtime
from .rules import known_tags
from .tag_files import InvalidTagFile, TagFile, read_tag_file_snapshot, tag_file_path
from .thumbs import async_index_new_file

_LOGGER = logging.getLogger(__name__)

ISSUE_LIBRARY_UNREADABLE = "library_unreadable"
ISSUE_BULK_DELETE_BLOCKED = "bulk_delete_blocked"
ISSUE_IMPORT_HOLD = "import_hold"
_READY_WRITE_FAILED = (
    "Frame Curator could not write the ready state to the coordination folder. Check that the folder can be written. "
    "The Home Assistant log and the Frame Curator notification have the details."
)
_PRIVATE_COPY = (
    "holds {} from an interrupted import. If the photo is in your library with all these tags, delete the folder. "
    "Otherwise move the photo and its .tags.json file to the Inbox."
)
_PRIVATE_LEFTOVER = (
    "is left from an interrupted import and needs a look by hand. Files in it: {}. Keep what you still need: move a photo "
    "and its .tags.json file to the Inbox, or add missing tags to the photo in Frame Curator. Imports continue when this name is gone."
)
_PRIVATE_CAUTION = "Do not replace a file in the Inbox without comparing. A photo from such a folder can be incomplete."

MAX_LIBRARY_IMAGE_BYTES = 200 * 1024 * 1024
AI_TAGGING_EDGE = 2048
_OPTIONAL_METADATA_ERRORS = {errno.EACCES, errno.EPERM, errno.ENOSYS, errno.EOPNOTSUPP}
_UNSUPPORTED_LINK_ERRORS = {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV}
_PRIMARY_CHANGED = "The library primary changed before this operation"


def _untagged_names(db_path):
    with metadata_connection(db_path) as conn:
        return [row[0] for row in conn.execute(
            "SELECT name FROM local_art WHERE ai_tagged_at IS NULL AND name IS NOT NULL ORDER BY rowid"
        )]


def _tag_media(conn, media, *args):
    return library_db.tag_local_art(conn, str(media.path), *args, provenance_only_when_unchanged=True)


class _ImportFileChangedError(OSError):
    """An import path no longer holds the version this operation inspected."""


class _IncompleteCopyError(OSError):
    """The Library copy failed its check. The Inbox pair is still in place."""


@dataclass(frozen=True, slots=True)
class ValidatedImage:
    """Original bytes, dimensions, and file version passed through the curator."""

    width: int
    height: int
    file_size: int
    original: bytes
    version: os.stat_result


def _read_library_image(hass, path: Path) -> ValidatedImage:
    """Read and validate a library original in HA's executor."""
    trusted_path = ensure_allowed_local_path(hass, path)
    with open_regular_local_file(trusted_path) as file_handle:
        version = os.fstat(file_handle.fileno())
        if version.st_size > MAX_LIBRARY_IMAGE_BYTES:
            raise UnsafeImageError("Image exceeds the library input size limit")
        data = file_handle.read(MAX_LIBRARY_IMAGE_BYTES + 1)
        if not same_file_version(version, trusted_path.lstat()):
            raise UnsafeImageError("Image changed while it was read")
    if len(data) > MAX_LIBRARY_IMAGE_BYTES:
        raise UnsafeImageError("Image exceeds the library input size limit")

    with BytesIO(data) as source, open_image(source, max_pixels=MAX_LIBRARY_IMAGE_PIXELS) as image:
        width, height = display_dimensions(image)
        image.verify()
    return ValidatedImage(width, height, len(data), data, version)


def _ai_payload(original: bytes, limits: tuple[int, int, int], max_edge: int = AI_TAGGING_EDGE) -> bytes:
    """Blocking: encode a separate, bounded JPEG for the selected provider."""
    max_bytes, max_pixels, max_dimension = limits
    edge = min(max_edge, max_dimension, isqrt(max_pixels))
    payload = downscale_for_focus(original, edge, max_pixels=MAX_LIBRARY_IMAGE_PIXELS, always_copy=True)
    if len(payload) > max_bytes:
        raise UnsafeImageError("JPEG copy exceeds the AI provider's input size limit")
    return payload


def library_image_files(directory: Path) -> list[Path]:
    """Blocking: the entries of ``directory`` with a library image suffix, by name.

    One rule for the inbox and the library scans (2.1.2: they had their own
    copies of the suffix set). Callers still check each entry's trust and type.
    """
    return sorted(
        (entry for entry in Path(directory).iterdir() if entry.suffix.lower() in LIBRARY_IMAGE_SUFFIXES),
        key=lambda entry: entry.name,
    )


def _is_registered_image_alias(
    image: Path, registered: Path, version: os.stat_result, registered_version: os.stat_result | None = None,
) -> bool:
    """Compare entries and reject an unstable lookup even if the inodes differ."""
    if registered_version is None:
        try:
            registered_version = registered.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return False
    is_alias = os.path.samestat(version, registered_version) and (
        image.parent == registered.parent or image.parent.samefile(registered.parent)
    )
    if is_alias and image.name != registered.name:
        if not has_exact_entry_name(image):
            raise _ImportFileChangedError(f"The scanned spelling is no longer visible: {image.name}")
        # Two visible spellings of the same inode are separate hard links.
        is_alias = not has_exact_entry_name(registered)
    if not same_file_version(registered_version, registered.lstat()):
        raise _ImportFileChangedError(f"File changed: {registered.name}")
    if not same_file_version(version, image.lstat()):
        raise _ImportFileChangedError(f"File changed: {image.name}")
    if is_alias and not same_file_version(version, registered_version):
        raise _ImportFileChangedError("The registered alias has a different file version")
    return is_alias


def _stored_path(registered: Path) -> Path | None:
    """The directory entry behind a registered name: the name itself, or another spelling on a share that ignores case."""
    with os.scandir(registered.parent) as entries:
        names = {entry.name for entry in entries if entry.name.casefold() == registered.name.casefold()}
    if registered.name in names:
        return registered
    spellings = map(registered.with_name, sorted(names))
    return next((path for path in spellings if _is_registered_image_alias(path, registered, path.lstat())), None)


def _analyzer_limits(analyzer) -> tuple[int, int, int]:
    """Return provider limits while supporting simple analyzer test adapters."""
    return (
        getattr(analyzer, "max_image_bytes", DEFAULT_MAX_IMAGE_BYTES),
        getattr(analyzer, "max_image_pixels", DEFAULT_MAX_IMAGE_PIXELS),
        getattr(analyzer, "max_image_dimension", DEFAULT_MAX_IMAGE_DIMENSION),
    )


def _load_import_tags(hass, image: Path, operation: str, ignored: set[Path] | None = None) -> TagFile | None:
    """Return None for no tag file and for an invalid one. Only an invalid one goes into ``ignored``."""
    try:
        return read_tag_file_snapshot(hass, image)
    except InvalidTagFile as err:
        _LOGGER.warning(
            "%s: Ignoring invalid tag file '%s'; it stays in place: %s", operation, tag_file_path(image).name, err,
        )
        if ignored is not None:
            ignored.add(tag_file_path(image))
        return None


def _require_current_file(hass, path: Path, expected: os.stat_result) -> None:
    if (
        ensure_allowed_local_path(hass, path.parent) != path.parent
        or not same_file_version(expected, path.lstat())
        or (path.name.endswith(".tags.json") and not has_exact_entry_name(path))
    ):
        raise _ImportFileChangedError(f"File changed: {path.name}")


@dataclass(frozen=True, slots=True)
class _ImportDigest:
    """Compact byte proof for final readback across a batch."""

    size: int
    digest: bytes

    @classmethod
    def from_bytes(cls, data: bytes) -> _ImportDigest:
        return cls(len(data), hashlib.sha256(data).digest())


def _verify_import_transition(hass, path: Path, data: bytes | _ImportDigest) -> os.stat_result:
    """Compare size and bytes. A network share can change file times and inodes on its own."""
    if ensure_allowed_local_path(hass, path.parent) != path.parent:
        raise _ImportFileChangedError(f"File changed: {path.name}")
    expected_digest = data.digest if isinstance(data, _ImportDigest) else None
    payload = memoryview(data) if isinstance(data, bytes) else None
    size = data.size if isinstance(data, _ImportDigest) else len(data)
    digest = hashlib.sha256() if expected_digest is not None else None
    with open_regular_local_file(path) as handle:
        fd = handle.fileno()
        if os.fstat(fd).st_size != size:
            raise _ImportFileChangedError(f"File changed: {path.name}")
        block_size = 1024 * 1024
        for offset in range(0, size, block_size):
            length = min(block_size, size - offset)
            block = handle.read(length)
            if len(block) != length or (payload is not None and block != payload[offset:offset + length]):
                raise _ImportFileChangedError(f"File changed: {path.name}")
            if digest is not None:
                digest.update(block)
        current, named = os.fstat(fd), path.lstat()
        if (
            current.st_size != size
            or named.st_size != size
            or not os.path.samestat(current, named)
            or (path.name.endswith(".tags.json") and not has_exact_entry_name(path))
        ):
            raise _ImportFileChangedError(f"File changed: {path.name}")
        if digest is not None and digest.digest() != expected_digest:
            raise _ImportFileChangedError(f"File changed: {path.name}")
    return current


def _refresh_cleanup_version(hass, path: Path, version: os.stat_result, data: bytes | _ImportDigest) -> os.stat_result:
    """Compare the bytes again only if the file metadata changed."""
    try:
        _require_current_file(hass, path, version)
    except _ImportFileChangedError:
        return _verify_import_transition(hass, path, data)
    return version


def _check_import_pair(hass, path: Path, image: ValidatedImage, tag_file: TagFile | None) -> None:
    _refresh_cleanup_version(hass, path, image.version, image.original)
    if tag_file is not None:
        _refresh_cleanup_version(hass, tag_file_path(path), tag_file.version, tag_file.data)


def _read_import_pair(
    hass, path: Path, operation: str, ignored: set[Path] | None = None,
) -> tuple[ValidatedImage, TagFile | None]:
    """Blocking: validate the image before taking a snapshot of its tag file."""
    image = _read_library_image(hass, path)
    # verify() accepts a cut-off JPEG. Without an AI provider nothing else decodes it.
    # A reserved batch is prepared as a whole, so one such photo would stop all of it.
    if operation != "Reserved Inbox":
        with BytesIO(image.original) as source, open_image(source, render_size=(1, 1)) as decoded:
            decoded.load()
    tag_file = _load_import_tags(hass, path, operation, ignored)
    _check_import_pair(hass, path, image, tag_file)
    return image, tag_file


def _check_sync_import_pair(
    hass, path: Path, image: ValidatedImage, tag_file: TagFile | None, case_variants: tuple[Path, ...],
) -> None:
    """Confirm that the pair is current and has no registered alias."""
    if any(_is_registered_image_alias(path, registered, image.version) for registered in case_variants):
        raise _ImportFileChangedError("Image now aliases a registered directory entry")
    _check_import_pair(hass, path, image, tag_file)


def _read_sync_import_pair(
    hass, path: Path, scanned_version: os.stat_result, case_variants: tuple[Path, ...],
    ignored: set[Path] | None = None,
) -> tuple[ValidatedImage, TagFile | None]:
    """Match the opened image to the one selected by the scan."""
    image, tag_file = _read_import_pair(hass, path, "Sync Library", ignored)
    if not same_file_version(scanned_version, image.version):
        raise _ImportFileChangedError(f"File changed since the scan: {path.name}")
    if case_variants:
        _check_sync_import_pair(hass, path, image, tag_file, case_variants)
    return image, tag_file


def _consume_tag_file(
    hass, image: Path, tag_file: TagFile | None, operation: str, *, directory: Path | None = None, effects=None,
) -> None:
    if tag_file is None:
        return
    try:
        _remove_import_file(
            hass, tag_file_path(image), tag_file.version, tag_file.data, directory=directory, effects=effects,
        )
    except OSError as err:
        _LOGGER.warning("%s: Kept tag file for '%s': %s", operation, image.name, err)
    except UnsafeLocalPathError:
        _LOGGER.warning("%s: Kept tag file for '%s': path left the allowed directories", operation, image.name)


def _discard_private_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as err:
        _LOGGER.warning("Could not clear private import file '%s': %s", path, err)


def _discard_empty_claim_directory(path: Path) -> None:
    try:
        path.rmdir()
    except OSError as err:
        if err.errno not in {errno.ENOTEMPTY, errno.EEXIST}:
            _LOGGER.warning("Could not remove import claim directory '%s': %s", path, err)


def _rename_noreplace(source: Path, destination: Path) -> None:
    """Rename with the destination check and move in one operation."""
    if os.name == "nt":
        os.rename(source, destination)
        return
    if sys.platform != "linux":
        raise OSError(errno.ENOTSUP, "Exclusive rename unavailable")

    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    # AT_FDCWD means resolve either relative path from the current directory.
    at_fdcwd, rename_noreplace = -100, 1
    args = (at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), rename_noreplace)
    if hasattr(libc, "renameat2"):
        result = libc.renameat2(*args)
    else:
        # Some Linux C libraries lack the wrapper (including musl versions).
        # These are the Linux architectures supported by Home Assistant.
        syscall = {"x86_64": 316, "aarch64": 276}.get(os.uname().machine)
        if syscall is None:
            raise OSError(errno.ENOSYS, "Exclusive rename unavailable")
        result = libc.syscall(ctypes.c_long(syscall), *args)
    if result != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), destination)


def _restore_claim(claimed: Path, path: Path) -> bool:
    """Restore without overwriting a newer file. Keep the claim if we cannot."""
    try:
        try:
            os.link(claimed, path, follow_symlinks=False)
        except OSError as err:
            if err.errno not in _UNSUPPORTED_LINK_ERRORS:
                raise
            _rename_noreplace(claimed, path)
        else:
            _discard_private_file(claimed)
    except OSError as err:
        _LOGGER.warning("Could not restore '%s' without overwriting another file. Check '%s': %s", path, claimed, err)
        return False
    return True


def _claim_import_file(
    hass, path: Path, expected: os.stat_result, claimed: Path, data: bytes, *,
    restore_on_error: bool = True, effects=None,
) -> os.stat_result:
    """Claim the public name and confirm its identity and bytes after rename."""
    if os.path.lexists(claimed):
        raise FileExistsError(f"Claim already exists: {claimed}")
    expected = _refresh_cleanup_version(hass, path, expected, data)
    if effects is not None:
        effects.begin()
        effects.record()
    try:
        path.rename(claimed)
    except OSError:
        # A remote filesystem can report failure after completing the rename.
        if effects is not None:
            try:
                claimed.lstat()
            except FileNotFoundError:
                try:
                    _refresh_cleanup_version(hass, path, expected, data)
                except (OSError, UnsafeLocalPathError):
                    pass
                else:
                    effects.discard_attempt()
            except OSError:
                pass
        raise
    try:
        return _verify_import_transition(hass, claimed, data)
    except (OSError, UnsafeLocalPathError):
        if restore_on_error:
            _restore_claim(claimed, path)
        else:
            _LOGGER.warning("Process Inbox: Check unverified source claim at '%s'", claimed)
        raise


def _remove_import_file(
    hass, path: Path, expected: os.stat_result, data: bytes, *,
    directory: Path | None = None,
    claim_name: str | None = None,
    effects=None,
) -> None:
    """Claim the public name, then delete only the version this import owns."""
    owns_directory = directory is None
    if directory is None:
        directory = Path(mkdtemp(prefix=".frame-curator-", dir=path.parent))
    claimed = directory / (claim_name or path.name)
    try:
        version = _claim_import_file(hass, path, expected, claimed, data, effects=effects)
        try:
            _refresh_cleanup_version(hass, claimed, version, data)
            claimed.unlink()
        except (OSError, UnsafeLocalPathError):
            _restore_claim(claimed, path)
            raise
    finally:
        if owns_directory:
            _discard_empty_claim_directory(directory)


def _copy_import_metadata(fd: int, source: os.stat_result) -> None:
    """Copy metadata when the destination share permits it."""
    try:
        os.fchmod(fd, stat.S_IMODE(source.st_mode) & 0o777)
    except OSError as err:
        if err.errno not in _OPTIONAL_METADATA_ERRORS:
            raise
    try:
        os.utime(fd, ns=(source.st_atime_ns, source.st_mtime_ns))
    except OSError as err:
        if err.errno not in _OPTIONAL_METADATA_ERRORS:
            raise


@dataclass(frozen=True, slots=True)
class _ImportOutput:
    version: os.stat_result | None  # None if a new file could not be identified.
    data: bytes


def _write_exclusive(
    path: Path, data: bytes, source_version: os.stat_result | None, created: dict[Path, _ImportOutput], *, effects=None,
) -> None:
    """Reserve a name, then write and sync the file. The caller confirms it before it relies on it."""
    count = 0
    if effects is not None:
        effects.begin()
    with path.open("xb", buffering=0) as handle:
        if effects is not None:
            effects.record()
        fd = handle.fileno()
        created[path] = _ImportOutput(None, b"")
        try:
            created[path] = _ImportOutput(os.fstat(fd), b"")
            count = handle.write(data) or 0
            if count != len(data):
                raise OSError(f"Incomplete write: {path.name}")
            if source_version is not None:
                _copy_import_metadata(fd, source_version)
            # A share can report a failed write only here.
            os.fsync(fd)
        finally:
            created[path] = _ImportOutput(os.fstat(fd), data[:count])


def _rollback_import_files(hass, created: dict[Path, _ImportOutput], directory: Path) -> bool:
    """Remove only our own outputs, image first so a surviving image keeps its tags."""
    complete = True
    for path, output in reversed(created.items()):
        try:
            _remove_import_file(hass, path, output.version, output.data, directory=directory)
        except FileNotFoundError:
            # A lookup can fail after the rename. Absence at the public name
            # alone does not prove the claimed file was removed.
            complete = False
        except _ImportFileChangedError as err:
            # A replacement image is not ours. Do not leave our sidecar next
            # to it, but still check that the sidecar itself is ours.
            _LOGGER.warning("Process Inbox: Could not roll back '%s': %s", path.name, err)
            complete = False
        except (OSError, UnsafeLocalPathError) as err:
            _LOGGER.warning("Process Inbox: Could not roll back '%s': %s", path.name, err)
            return False
    return complete


def _discard_incomplete_copy(created: dict[Path, _ImportOutput], error: OSError) -> None:
    """Remove our new files while the Inbox still holds the original pair, then skip this photo."""
    for path, output in reversed(created.items()):
        if output.version is None:
            raise OSError(f"Could not identify the new file {path.name}") from error
        try:
            if not os.path.samestat(output.version, path.lstat()):
                return  # This can be another file. The caller keeps it and reports the failure.
            path.unlink()
        except FileNotFoundError:
            pass
    raise _IncompleteCopyError(str(error)) from error


def _impossible_sidecar_name(path: Path, error: OSError) -> bool:
    """Distinguish a rejected sidecar component from a failed regular lookup."""
    if error.errno != errno.ENAMETOOLONG or not path.name.endswith(".tags.json"):
        return False
    limit = os.pathconf(path.parent, "PC_NAME_MAX")
    return 0 < limit < len(os.fsencode(path.name))


def _sync_import_file(hass, path: Path, version: os.stat_result) -> None:
    """Sync the exact version the import owns."""
    _require_current_file(hass, path, version)
    with open_regular_local_file(path) as handle:
        if not same_file_version(version, os.fstat(handle.fileno())):
            raise _ImportFileChangedError(f"File changed before sync: {path.name}")
        os.fsync(handle.fileno())


def _sync_inbox_output(
    hass, path: Path, version: os.stat_result, data: bytes | _ImportDigest,
) -> os.stat_result:
    """Sync a Library copy before the import relies on it."""
    with open_regular_local_file(path) as handle:
        os.fsync(handle.fileno())
    return _refresh_cleanup_version(hass, path, version, data)


def _sync_import_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _copy_import_pair(
    hass, source: Path, library: Path, image: ValidatedImage, tag_file: TagFile | None,
    reserved_names: set[str], make_claims: Callable[[], Path], effects=None,
) -> tuple[Path, dict[Path, _ImportOutput]]:
    """Copy into a free library name, including names reserved in the database."""
    name_limit = os.pathconf(library, "PC_NAME_MAX")
    stem_limit = name_limit - len(os.fsencode(source.suffix))
    if tag_file is not None:
        stem_limit -= len(os.fsencode(tag_file_path(source).name)) - len(os.fsencode(source.name))
    number = 0
    while True:
        suffix = f"_{number}" if number else ""
        stem = source.stem
        while name_limit > 0 and len(os.fsencode(stem)) + len(suffix) > stem_limit:
            stem = stem[:-1]
            if not stem:
                raise OSError("No room for a unique library name")
        dest = library / f"{stem}{suffix}{source.suffix}"
        dest_tag = tag_file_path(dest)
        number += 1
        # lexists includes dangling symlinks. Exclusive creates close the gap
        # between this fast collision check and claiming the two names.
        if dest.name.casefold() in reserved_names or os.path.lexists(dest):
            continue
        try:
            dest_tag.lstat()
        except FileNotFoundError:
            reserve_sidecar = True
        except OSError as err:
            # Some mounts accept names whose byte length exceeds NAME_MAX.
            # Skip the placeholder only if the lookup rejects this component
            # and there are no source tags to write.
            if tag_file is not None or not _impossible_sidecar_name(dest_tag, err):
                raise
            reserve_sidecar = False
        else:
            continue
        if ensure_allowed_local_path(hass, library) != library:
            raise OSError("Library directory changed")
        library_claims = make_claims()
        created: dict[Path, _ImportOutput] = {}

        try:
            if reserve_sidecar:
                _write_exclusive(
                    dest_tag, tag_file.data if tag_file else b"", tag_file.version if tag_file else None, created,
                    effects=effects,
                )
            _write_exclusive(dest, image.original, image.version, created, effects=effects)
        except FileExistsError as err:
            if not _rollback_import_files(hass, created, library_claims):
                raise OSError(f"Could not confirm rollback of the outputs for {dest.name}") from err
            continue
        except (OSError, UnsafeLocalPathError) as err:
            _discard_incomplete_copy(created, err)
            _rollback_import_files(hass, created, library_claims)
            raise
        return dest, created


@dataclass(frozen=True, slots=True)
class _PendingInboxImport:
    source: Path
    source_claims: Path
    library_claims: Path
    dest: Path
    created: dict[Path, _ImportOutput]
    source_tag: TagFile | None
    source_version: os.stat_result
    private_tag: _ImportOutput | None

    @property
    def version(self) -> os.stat_result:
        return self.created[self.dest].version

    @property
    def dest_tag(self) -> TagFile | None:
        if self.source_tag is None:
            return None
        return replace(self.source_tag, version=self.created[tag_file_path(self.dest)].version, initial_version=None)


def _move_import_pair(
    hass, source: Path, library: Path, image: ValidatedImage, tag_file: TagFile | None, reserved_names: set[str],
    *, recheck_source=None, effects=None,
) -> _PendingInboxImport:
    """Prepare both recovery directories before writing either destination."""
    _check_import_pair(hass, source, image, tag_file)
    if ensure_allowed_local_path(hass, library) != library:
        raise OSError("Library directory changed")
    source_claims = library_claims = private_tag = None
    private_files: dict[Path, _ImportOutput] = {}

    def make_claims():
        nonlocal source_claims, library_claims
        if library_claims is None:
            source_claims = Path(mkdtemp(prefix=".frame-curator-", dir=source.parent))
            library_claims = Path(mkdtemp(prefix=".frame-curator-", dir=library))
        return library_claims

    try:
        dest, created = _copy_import_pair(hass, source, library, image, tag_file, reserved_names, make_claims, effects)
        private_tag = tag_file_path(source_claims / source.name)
        claiming = False
        try:
            dest_tag = tag_file_path(dest)
            if tag_file is None and dest_tag in created:
                placeholder = created[dest_tag]
                _remove_import_file(
                    hass, dest_tag, placeholder.version, placeholder.data, directory=library_claims,
                )
                del created[dest_tag]
            _sync_import_directory(library)
            if tag_file is not None:
                # Needs disk space, so write it before the original moves.
                _write_exclusive(private_tag, tag_file.data, None, private_files)
            _check_import_pair(hass, source, image, tag_file)
            if recheck_source is not None:
                recheck_source()
            # The one check of the Library copy. The original leaves the Inbox only after it.
            for path, output in created.items():
                created[path] = replace(output, version=_verify_import_transition(hass, path, output.data))
            claiming = True
            source_version = _claim_import_file(
                hass, source, image.version, source_claims / source.name, image.original, restore_on_error=False,
                effects=effects,
            )
        except (OSError, UnsafeLocalPathError) as err:
            if not claiming:
                try:
                    _verify_import_transition(hass, source, image.original)
                except (OSError, UnsafeLocalPathError):
                    claiming = True  # The original is lost. Save its bytes before removing the Library copy.
            if claiming:
                _preserve_after_failed_claim(hass, source, image, tag_file, source_claims)
            else:
                _discard_incomplete_copy(created, err)
            _rollback_import_files(hass, created, library_claims)
            raise
        return _PendingInboxImport(
            source, source_claims, library_claims, dest, created, tag_file, source_version, private_files.get(private_tag),
        )
    except (OSError, UnsafeLocalPathError, CoordinationBlocked):
        if private_tag in private_files:
            _discard_private_file(private_tag)
        if source_claims is not None:
            _discard_empty_claim_directory(source_claims)
        if library_claims is not None:
            _discard_empty_claim_directory(library_claims)
        raise


def _remove_inbox_source_tag(hass, pending: _PendingInboxImport) -> None:
    """Clear only the original sidecar. Keep any newer public file."""
    if pending.source_tag is None:
        return
    path = tag_file_path(pending.source)
    tag = pending.source_tag
    try:
        _remove_import_file(
            hass, path, tag.version, tag.data,
            directory=pending.source_claims, claim_name=".claimed-source-tag",
        )
    except FileNotFoundError:
        pass
    except (OSError, UnsafeLocalPathError) as err:
        _LOGGER.warning("Process Inbox: Kept inbox tag file for '%s': %s", pending.source.name, err)


def _verify_private_inbox_pair(
    hass, pending: _PendingInboxImport, image: Path,
) -> tuple[os.stat_result, os.stat_result | None]:
    """Verify the recovery copy before using it to justify destructive cleanup."""
    version = _verify_import_transition(hass, image, pending.created[pending.dest].data)
    tag_version = None
    if tag := pending.private_tag:
        tag_version = _verify_import_transition(hass, tag_file_path(image), tag.data)
    return version, tag_version


def _save_inbox_recovery(hass, source: Path, data: bytes, tag: TagFile | None) -> Path:
    """Write and sync the original validated payloads at fresh private names."""
    parent = source.parent
    if ensure_allowed_local_path(hass, parent) != parent:
        raise UnsafeLocalPathError("Inbox directory changed")
    directory = Path(mkdtemp(prefix=".frame-curator-recovery-", dir=parent))
    image = directory / source.name
    written: dict[Path, _ImportOutput] = {}
    if tag is not None:
        _write_exclusive(tag_file_path(image), tag.data, None, written)
    _write_exclusive(image, data, None, written)
    _sync_import_directory(directory)
    _sync_import_directory(parent)
    for attempt in range(2):
        confirmed = {path: _recheck_new_recovery_file(hass, path, output) for path, output in written.items()}
        try:
            for path, version in confirmed.items():
                _require_current_file(hass, path, version)
        except _ImportFileChangedError:
            if attempt:
                raise
            # A new private file can settle after its readback. Repeat the
            # whole proof once, against the versions and bytes we wrote.
        else:
            break
    return image


def _recheck_new_recovery_file(hass, path: Path, output: _ImportOutput) -> os.stat_result:
    """Establish the final byte proof for a new private recovery file."""
    version = _verify_import_transition(hass, path, output.data)
    if not same_file_identity_and_attributes(output.version, version):
        raise _ImportFileChangedError(f"Recovery file changed: {path.name}")
    return version


def _preserve_after_failed_claim(
    hass, source: Path, image: ValidatedImage, tag: TagFile | None, source_claims: Path,
) -> None:
    """Prove the source survived the failed rename before removing any Library copy."""
    try:
        version = _verify_import_transition(hass, source, image.original)
        if tag is not None:
            tag_version = _verify_import_transition(hass, tag_file_path(source), tag.data)
            tag = replace(tag, version=tag_version)
        _check_import_pair(hass, source, replace(image, version=version), tag)
    except (OSError, UnsafeLocalPathError) as err:
        if tag is not None:
            # Keep the original sidecar away from another image of this
            # name. Use a non-sidecar name beside any unverified claim.
            try:
                _claim_import_file(
                    hass, tag_file_path(source), tag.version, source_claims / ".claimed-source-tag", tag.data,
                )
            except FileNotFoundError:
                pass
            except (OSError, UnsafeLocalPathError) as tag_error:
                _LOGGER.warning("Process Inbox: Kept inbox tag file for '%s': %s", source.name, tag_error)
        try:
            recovery = _save_inbox_recovery(hass, source, image.original, tag)
        except (OSError, UnsafeLocalPathError) as recovery_error:
            raise OSError(
                f"Could not confirm recovery for {source.name}; kept Library outputs for reconciliation: {recovery_error}",
            ) from recovery_error
        _LOGGER.warning("Process Inbox: Reconcile '%s'. Saved a verified recovery pair at '%s': %s", source.name, recovery, err)


def _rollback_inbox_import(hass, pending: _PendingInboxImport) -> None:
    """A rejected registration must leave no new bytes at the registered name."""
    source = pending.source
    private_image = pending.source_claims / source.name
    restored = False
    try:
        try:
            private_version, private_tag_version = _verify_private_inbox_pair(hass, pending, private_image)
            can_restore = True
            if tag := pending.source_tag:
                try:
                    _refresh_cleanup_version(hass, tag_file_path(source), tag.version, tag.data)
                except (OSError, UnsafeLocalPathError):
                    can_restore = False
            _require_current_file(hass, private_image, private_version)
            if private_tag_version is not None:
                _require_current_file(hass, tag_file_path(private_image), private_tag_version)
        except (OSError, UnsafeLocalPathError) as err:
            try:
                recovery = _save_inbox_recovery(hass, source, pending.created[pending.dest].data, pending.source_tag)
            except (OSError, UnsafeLocalPathError) as recovery_error:
                _LOGGER.warning(
                    "Process Inbox: Could not confirm recovery for '%s'. Kept Library outputs for reconciliation: %s",
                    source.name, recovery_error,
                )
                return
            _LOGGER.warning("Process Inbox: Reconcile '%s'. Saved a verified recovery pair at '%s': %s", source.name, recovery, err)
        else:
            if can_restore:
                restored = _restore_claim(private_image, source)
            else:
                _LOGGER.warning("Process Inbox: Kept original pair at '%s': the public sidecar changed", private_image)
            if restored and private_tag_version is not None:
                private_tag = tag_file_path(private_image)
                try:
                    _refresh_cleanup_version(hass, private_tag, private_tag_version, pending.private_tag.data)
                    _discard_private_file(private_tag)
                except (OSError, UnsafeLocalPathError) as err:
                    _LOGGER.warning("Process Inbox: Could not clear private tag file '%s': %s", private_tag, err)
        if not restored:
            # The private copy already has the validated tags. Do not let the
            # public copy pair with an unrelated image of the same name.
            _remove_inbox_source_tag(hass, pending)
        _rollback_import_files(hass, pending.created, pending.library_claims)
    finally:
        _discard_empty_claim_directory(pending.source_claims)
        _discard_empty_claim_directory(pending.library_claims)


def _refresh_inbox_outputs(hass, created: dict[Path, _ImportOutput]) -> None:
    """Refresh only the files this Inbox operation created."""
    for path, output in created.items():
        version = _refresh_cleanup_version(hass, path, output.version, output.data)
        created[path] = replace(output, version=version)


def _finish_inbox_import(hass, pending: _PendingInboxImport, registered: bool) -> None:
    """Release the Inbox pair. The Library copy passed its check before the claim."""
    private_image = pending.source_claims / pending.source.name
    try:
        version, _ = _verify_private_inbox_pair(hass, pending, private_image)
        _refresh_cleanup_version(hass, private_image, version, pending.created[pending.dest].data)
        _discard_private_file(private_image)
        if pending.private_tag is not None and not os.path.lexists(private_image):
            _discard_private_file(tag_file_path(private_image))
        if registered:
            _consume_tag_file(hass, pending.dest, pending.dest_tag, "Process Inbox", directory=pending.library_claims)
        _remove_inbox_source_tag(hass, pending)
    except (OSError, UnsafeLocalPathError) as err:
        _LOGGER.warning("Process Inbox: Could not settle Inbox cleanup for '%s': %s", pending.source.name, err)
    finally:
        _discard_empty_claim_directory(pending.source_claims)
        _discard_empty_claim_directory(pending.library_claims)


@dataclass(frozen=True, slots=True)
class _InboxDuplicate:
    path: Path
    version: os.stat_result
    digest: _ImportDigest


@dataclass(frozen=True, slots=True)
class _MergedInboxDuplicate:
    duplicate: _InboxDuplicate
    epoch: str
    row: sqlite3.Row
    absent: tuple[Path, ...]
    changed: bool


type _InboxCandidates = dict[int, dict[Path, os.stat_result]]


def _snapshot_inbox_candidates(hass, db_path, library: Path) -> _InboxCandidates:
    """Group registered images by current file size, keeping their stat versions."""
    candidates: _InboxCandidates = {}
    if db_path is None or ensure_allowed_local_path(hass, library) != library:
        return candidates
    with metadata_connection(db_path) as conn:
        paths = conn.execute(
            "SELECT name, file_path FROM local_art WHERE name IS NOT NULL",
        ).fetchall()
    for name, raw_path in paths:
        path = library / name
        if path.name != name or str(path) != raw_path or not is_library_image(name):
            continue
        try:
            version = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(version.st_mode):
            candidates.setdefault(version.st_size, {})[path] = version
    return candidates


def _find_inbox_duplicate(hass, candidates: _InboxCandidates, source: Path, image: ValidatedImage) -> _InboxDuplicate | None:
    """Check live bytes only for images of the same size in this batch."""
    matches = candidates.get(image.file_size)
    if not matches:
        return None
    digest = _ImportDigest.from_bytes(image.original)
    for path, version in sorted(matches.items()):
        if path.parent == source.parent:
            continue
        try:
            if _stored_path(path) is None:
                continue
            version = _verify_import_transition(hass, path, digest)
        except (_ImportFileChangedError, FileNotFoundError):
            continue  # A changed or missing Library photo is not a duplicate.
        return _InboxDuplicate(path, version, digest)
    return None


def _duplicate_row(conn, path):
    conn.row_factory = sqlite3.Row
    return conn.execute(
        "SELECT rowid, * FROM local_art WHERE name=? AND file_path=?", (path.name, str(path)),
    ).fetchone()


def _duplicate_sidecar_version(path):
    try:
        version = path.lstat()
    except OSError as err:
        if err.errno == errno.ENOENT or _impossible_sidecar_name(path, err):
            return None
        raise
    return version if has_exact_entry_name(path) else None


def _restore_duplicate_claims(hass, source, private_image, tag_file) -> None:
    """Restore the sidecar first. Keep the private pair if either link fails."""
    if tag_file is None:
        _restore_claim(private_image, source)
        return
    sidecar = tag_file_path(source)
    private_tag = tag_file_path(private_image)
    try:
        os.link(private_tag, sidecar, follow_symlinks=False)
    except OSError as err:
        _LOGGER.warning("Process Inbox: Kept duplicate claim at '%s': %s", private_image.parent, err)
        return
    try:
        os.link(private_image, source, follow_symlinks=False)
    except OSError as err:
        _LOGGER.warning("Process Inbox: Kept duplicate claim at '%s': %s", private_image.parent, err)
        # Remove only the sidecar link this operation created. If it cannot
        # be removed safely, leave it without publishing its image.
        try:
            published = sidecar.lstat()
            if os.path.samestat(published, private_tag.lstat()):
                _remove_import_file(hass, sidecar, published, tag_file.data)
        except (OSError, UnsafeLocalPathError) as err:
            _LOGGER.warning("Process Inbox: Could not clear sidecar link for '%s': %s", source.name, err)
        return
    _discard_private_file(private_image)
    _discard_private_file(private_tag)


def _merge_inbox_duplicate(hass, database, duplicate, source, image, tag_file, *, recheck=None, effects=None):
    """Confirm the Library photo, claim the pair, commit its tags, then delete the pair."""
    path = duplicate.path
    sidecar = tag_file_path(source)
    retained_tag = _duplicate_sidecar_version(sidecar) if tag_file is None else None
    if tag_file is None and _load_import_tags(hass, source, "Process Inbox") is not None:
        raise _ImportFileChangedError(f"New tag file for {source.name}")
    claims = None
    private_version = private_tag_version = None
    may_have_committed = False
    recovery = None

    def require_expected_sidecar():
        current = _duplicate_sidecar_version(sidecar)
        if current is None and retained_tag is None:
            return
        if current is None or retained_tag is None or not same_file_version(current, retained_tag):
            raise _ImportFileChangedError(f"New or changed tag file for {source.name}")

    try:
        with database(write=True) as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            epoch = library_db.current_epoch(conn)
            if (row := _duplicate_row(conn, path)) is None:
                raise _ImportFileChangedError(f"Duplicate Library row changed: {path.name}")
            if recheck is not None:
                recheck()
            _check_import_pair(hass, source, image, tag_file)
            _sync_inbox_output(hass, path, duplicate.version, duplicate.digest)
            _sync_import_directory(path.parent)
            version = _verify_import_transition(hass, path, duplicate.digest)
            claims = Path(mkdtemp(prefix=".frame-curator-", dir=source.parent))
            private_image = claims / source.name
            private_tag = tag_file_path(private_image) if tag_file is not None else None
            private_version = _claim_import_file(hass, source, image.version, private_image, image.original, effects=effects)
            if tag_file is not None:
                private_tag_version = _claim_import_file(
                    hass, sidecar, tag_file.version, private_tag, tag_file.data,
                )
            _sync_import_directory(claims)
            _sync_import_directory(source.parent)
            private_version = _refresh_cleanup_version(hass, private_image, private_version, image.original)
            if private_tag is not None:
                private_tag_version = _refresh_cleanup_version(hass, private_tag, private_tag_version, tag_file.data)
            require_expected_sidecar()
            changed = library_db.update_specified_tags(conn, row, tag_file.tags if tag_file is not None else [], [])
            expected = _duplicate_row(conn, path)
            may_have_committed = True

        # Allocate and sync a private recovery pair before unlinking any
        # claim. A failed final check must not depend on free disk space.
        recovery = _save_inbox_recovery(hass, source, image.original, tag_file)
        with database(write=True) as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            if library_db.current_epoch(conn) != epoch or _duplicate_row(conn, path) != expected:
                raise _ImportFileChangedError(f"Duplicate Library row changed: {path.name}")
            require_expected_sidecar()
            if private_tag is not None:
                _refresh_cleanup_version(hass, private_tag, private_tag_version, tag_file.data)
                private_tag.unlink()
            _refresh_cleanup_version(hass, private_image, private_version, image.original)
            require_expected_sidecar()
            private_image.unlink()
            require_expected_sidecar()
            # Release the reserved recovery copy only after the final check
            # while other Library writers are still excluded.
            _discard_private_file(recovery)
            if tag_file is not None:
                _discard_private_file(tag_file_path(recovery))
            _discard_empty_claim_directory(recovery.parent)
    except Exception:
        if may_have_committed:
            # Do not put a possibly committed sidecar back in the public Inbox.
            _LOGGER.warning("Process Inbox: Check the duplicate recovery pair at '%s'", recovery or claims)
        elif private_version is not None:
            try:
                _refresh_cleanup_version(hass, private_image, private_version, image.original)
                if private_tag_version is not None:
                    _refresh_cleanup_version(hass, private_tag, private_tag_version, tag_file.data)
                elif tag_file is not None:
                    _refresh_cleanup_version(hass, sidecar, tag_file.version, tag_file.data)
                _restore_duplicate_claims(hass, source, private_image, tag_file if private_tag_version else None)
            except (OSError, UnsafeLocalPathError) as err:
                _LOGGER.warning("Process Inbox: Kept duplicate claim at '%s': %s", claims, err)
        raise
    finally:
        if claims is not None:
            _discard_empty_claim_directory(claims)
    _LOGGER.info("Process Inbox: Merged duplicate '%s' into '%s'", source.name, path.name)
    absent = (source, sidecar) if tag_file is not None else (source,)
    return _MergedInboxDuplicate(replace(duplicate, version=version), epoch, expected, absent, changed)


class _UnresolvedImportClaims(OSError):
    """A media root still contains claims from an earlier import."""


@dataclass(slots=True)
class _CoordinationEvidence:
    """Verify the changes that a coordinated operation attempted."""

    certain: bool = True
    stop: bool = False  # Import no more photos. Unlike ``certain``, this does not decide about the hold.
    effects: ConsumerEffects | None = None
    roots: dict[Path, os.stat_result] = field(default_factory=dict)
    committed: dict[str, frozenset[str]] = field(default_factory=dict)
    absent: set[Path] = field(default_factory=set)
    ignored: set[Path] = field(default_factory=set)  # Invalid tag files. They stay in place.
    removed: set[str] = field(default_factory=set)
    expected_paths: dict[str, int] | None = None

    def record_commit(self, image: Path, tag_file: TagFile | None) -> None:
        self.committed[str(image)] = frozenset(known_tags(tag_file.tags)) if tag_file else frozenset()
        self.absent.add(tag_file_path(image))
        if self.expected_paths is not None:
            self.expected_paths[str(image)] = 1

    def record_duplicate(self, merged: _MergedInboxDuplicate) -> None:
        self.committed[str(merged.duplicate.path)] = frozenset(known_tags([merged.row["specified_tags"]]))
        self.absent.update(merged.absent)

    def check_roots(self, hass, configured_roots, sync: bool) -> None:
        current = {}
        claims = []
        for folder in configured_roots:
            root = ensure_allowed_local_path(hass, folder)
            with os.scandir(root) as entries:
                claims.extend(entry.path for entry in entries if entry.name.startswith(".frame-curator-"))
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                current[root] = os.fstat(fd)
                if sync:
                    os.fsync(fd)
            finally:
                os.close(fd)
        if claims:
            raise _UnresolvedImportClaims(
                f"Unresolved import claims: {', '.join(sorted(claims))}. "
                "You can delete empty claim folders when no import is running. Keep non-empty claims for reconciliation."
            )
        if len({(info.st_dev, info.st_ino) for info in current.values()}) != len(configured_roots):
            raise OSError("The Inbox and Library coincide")
        if self.roots and (
            current.keys() != self.roots.keys()
            or any(not os.path.samestat(info, self.roots[root]) for root, info in current.items())
        ):
            raise OSError("A media folder changed")
        self.roots = current

    def check_files(self, hass, configured_roots) -> None:
        for path in self.absent - self.ignored:
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            except OSError as err:
                if _impossible_sidecar_name(path, err):
                    continue
                raise
            raise OSError("An imported name still has a file that should be absent")
        for raw_path in self.removed:
            path = ensure_allowed_local_path(hass, raw_path)
            try:
                path.stat()
            except FileNotFoundError:
                continue
            raise OSError("A removed row still has a file")
        self.check_roots(hass, configured_roots, sync=True)


@contextmanager
def _naming(path: Path):
    """Put the path into a read error that lacks one."""
    try:
        yield
    except (OSError, UnsafeLocalPathError) as err:
        if getattr(err, "filename", None):
            raise
        raise OSError(getattr(err, "errno", None), getattr(err, "strerror", None) or str(err), str(path)) from err


@dataclass(slots=True)
class _HoldReport:
    """What keeps a found consumer hold. ``reason`` means: no verdict."""

    reason: str | None = None
    extra: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return self.reason is None and not (self.extra or self.missing or self.folders)


def _hold_details(report: _HoldReport, limit: int | None = 10) -> str:
    """Tell the user what to do by hand, for at most ``limit`` names per group."""
    def cut(names):
        shown = sorted(names)[:limit]
        return ", ".join(shown) + (f" and {len(names) - len(shown)} more" if len(names) > len(shown) else "")

    parts = []
    if report.reason is not None:
        expected = f" Expected: {cut(report.missing)}." if report.missing else ""
        parts.append(f"Frame Curator cannot check this yet: {report.reason}.{expected}")
    elif report.extra:
        parts.append(
            f"In the Library folder but not in the library: {cut(report.extra)}. The file can be incomplete, even if it opens. "
            "If the Inbox has a file with this name, compare the two and delete the one you do not want. "
            "If not, check the photo and move it to the Inbox together with its .tags.json file."
        )
    parts.extend(report.folders[:limit])
    if limit is not None and len(report.folders) > limit:
        parts.append(f"There are {limit} folders above and {len(report.folders) - limit} more.")
    if report.reason is None and report.missing:
        parts.append(
            f"In the library but missing from the Library folder, or its file is empty: {cut(report.missing)}. "
            "Put the files back, or delete these photos in Frame Curator."
        )
    parts.append(
        "Folders that start with a dot are hidden. Frame Curator checks again about every 15 minutes and continues by itself."
    )
    return "\n\n".join(parts)


def _read_hold_file(hass, path: Path) -> ValidatedImage:
    """Read a file without decoding it. A cut-off photo can still open."""
    with _naming(path):
        ensure_allowed_local_path(hass, path)
        with open_regular_local_file(path) as file:
            version, data = os.fstat(file.fileno()), file.read(MAX_LIBRARY_IMAGE_BYTES + 1)
        if len(data) > MAX_LIBRARY_IMAGE_BYTES:
            raise OSError(errno.EFBIG, "The file is too large to compare")
    return ValidatedImage(0, 0, len(data), data, version)


def _hold_tag_bytes(hass, image: Path, tags: set[str] | None = None) -> bytes | None:
    """The tag file's bytes: None without a tag file, b"" for an empty one. Adds its tags to ``tags``."""
    path = tag_file_path(image)
    with _naming(path):
        try:
            tag_file = read_tag_file_snapshot(hass, image)
        except InvalidTagFile:
            if _read_hold_file(hass, path).original:
                raise InvalidTagFile(f"tag file {path.parent.name}/{path.name} cannot be read") from None
            return b""
    if tag_file is not None and tags is not None:
        tags.update(known_tags(tag_file.tags))
    return tag_file and tag_file.data


def _remove_hold_copy(hass, db_path, seen, photo, twin, data, tags, required=None) -> bool:
    """Delete a copy whose twin stays, if nothing changed since the check. True means: judge again."""
    order = [photo, tag_file_path(photo)] if tags[photo] is not None else [photo]
    with metadata_connection(db_path, "rw") as conn:
        conn.execute("BEGIN IMMEDIATE")
        if {row[0] for row in conn.execute("SELECT file_path FROM local_art WHERE file_path IS NOT NULL")} != seen:
            return True
        if required is not None:
            order.reverse()  # The private photo goes last: its folder names what a stop leaves behind.
            row = _duplicate_row(conn, twin)
            if row is None or not required <= set(known_tags([row["specified_tags"]])):
                return False
        try:
            for path in (photo, twin):
                _verify_import_transition(hass, path, data)
            if any(_hold_tag_bytes(hass, path) != value for path, value in tags.items()):
                return False
        except (_ImportFileChangedError, InvalidTagFile):
            return False
        for path in order:
            path.unlink()
    return True


def _hold_pass(hass, inbox_dir, library_dir, db_path, remove: bool, folders_only: bool) -> tuple[_HoldReport, bool]:
    """Compare entries and files. The second value means: something was removed or changed, so judge again.

    ``folders_only`` looks at the private folders alone and reads no other photo.
    """
    library, inbox = ensure_allowed_local_path(hass, library_dir), ensure_allowed_local_path(hass, inbox_dir)
    if library_folders_overlap(library_dir, inbox_dir):
        return _HoldReport("the Inbox and Library folders overlap"), False
    if (reason := library_unreadable_reason(hass, library)) not in (None, NO_IMAGES_REASON):
        return _HoldReport(reason), False
    with metadata_connection(db_path) as conn:
        entries = conn.execute("SELECT name, file_path FROM local_art WHERE file_path IS NOT NULL").fetchall()
    listed = [] if folders_only else library_image_files(library)

    def has_content(path):
        """Read one byte, decode nothing. None: not found. An offline share must not look like that, so other errors stay errors."""
        with _naming(path):
            try:
                with open_regular_local_file(path) as file:
                    return bool(os.read(file.fileno(), 1))
            except (FileNotFoundError, UnsafeLocalPathError):
                return None

    report, changed = _HoldReport(), False
    seen = {raw_path for _, raw_path in entries}
    registered: dict[str, set[Path]] = {}
    expected, absent, found_any, found_direct = [], [], False, False
    for name, raw_path in entries:
        name = name or Path(raw_path).name
        try:
            path = ensure_allowed_local_path(hass, raw_path)
        except UnsafeLocalPathError:
            report.missing += [] if folders_only else [name]
            continue
        registered.setdefault(str(path).casefold(), set()).add(path)
        if folders_only:
            continue
        content = has_content(path)
        found = content is not None
        if not content:
            report.missing.append(name)
            absent.append(path)
        if path.is_relative_to(library):
            expected.append(name)
            found_any |= found
            found_direct |= found and path.parent == library
    not_mounted = _HoldReport(
        f"none of the library's photos is in the Library folder {library}. The folder looks empty or is not mounted",
        missing=expected,
    )
    if expected and not found_any:
        return not_mounted, any(map(has_content, absent))

    def is_registered(path):
        """An entry points to this file, also under another spelling on a share that ignores case."""
        spellings = registered.get(str(path).casefold(), ())
        return path in spellings or any(_is_registered_image_alias(path, other, path.lstat()) for other in spellings)

    candidates = cache(partial(_snapshot_inbox_candidates, hass, db_path, library))

    def finish_cleanup(photo):
        """Remove a private copy of a photo that is in the library with all its tags."""
        data = _read_hold_file(hass, photo)
        match = _find_inbox_duplicate(hass, candidates(), photo, data)
        if match is None or str(tag_file_path(photo)).casefold() in registered:
            return False
        required = set()
        tags = {path: _hold_tag_bytes(hass, path, required) for path in (photo, inbox / photo.name)}
        return remove and _remove_hold_copy(hass, db_path, seen, photo, match.path, data.original, tags, required)

    def undo_copy(photo):
        """Remove a Library copy without an entry if the same photo with the same tags waits in the Inbox."""
        source = inbox / photo.name
        try:
            if not stat.S_ISREG(source.lstat().st_mode) or str(tag_file_path(photo)).casefold() in registered:
                return False
        except FileNotFoundError:
            return False
        data = _read_hold_file(hass, photo).original
        if data != _read_hold_file(hass, source).original:
            return False
        tags = {path: _hold_tag_bytes(hass, path) for path in (photo, source)}
        same_tags = (tags[photo] or None) == (tags[source] or None)
        return same_tags and remove and _remove_hold_copy(hass, db_path, seen, photo, source, data, tags)

    for root in (inbox, library):
        with os.scandir(root) as found:
            private = sorted(entry.path for entry in found if entry.name.startswith(".frame-curator-"))
        for folder in map(Path, private):
            is_folder, note = stat.S_ISDIR(folder.lstat().st_mode), ""
            names = sorted(os.listdir(folder)) if is_folder else []
            photos = [folder / name for name in names if is_library_image(name) and stat.S_ISREG((folder / name).lstat().st_mode)]
            single = len(photos) == 1 and {*names} <= {photos[0].name, tag_file_path(photos[0]).name} and not is_registered(photos[0])
            try:
                removed = finish_cleanup(photos[0]) if single else remove and is_folder and not names
            except InvalidTagFile as err:
                removed, note = False, f" ({err})"
            if removed:
                _discard_empty_claim_directory(folder)
                changed |= single or not os.path.lexists(folder)
                if not os.path.lexists(folder):
                    continue
            text = _PRIVATE_COPY if single else _PRIVATE_LEFTOVER
            report.folders.append(f"{folder} {text.format((', '.join(names) or 'none') + note)} {_PRIVATE_CAUTION}")

    for path in listed:
        if path in registered.get(str(path).casefold(), ()) or not stat.S_ISREG(path.lstat().st_mode) or is_registered(path):
            continue
        try:
            removed, note = undo_copy(path), ""
        except InvalidTagFile as err:
            removed, note = False, f" ({err})"
        changed |= removed
        report.extra += [] if removed else [path.name + note]

    # The share can go away during the check.
    if (reason := library_unreadable_reason(hass, library)) not in (None, NO_IMAGES_REASON):
        return _HoldReport(reason), changed
    if reason is not None and found_direct:
        return not_mounted, changed
    # A photo that is back was never missing: the share was away for a moment.
    return report, changed or any(map(has_content, absent))


def _check_hold(hass, inbox_dir, library_dir, db_path, folders_only=False) -> _HoldReport:
    """Blocking: judge a found hold. A failed read gives no verdict, so the hold stays."""
    try:
        report, changed = _hold_pass(hass, inbox_dir, library_dir, db_path, True, folders_only)
        if changed:  # Only a verdict on fresh data, with no removal in it, can be clean.
            report, changed = _hold_pass(hass, inbox_dir, library_dir, db_path, False, folders_only)
        return _HoldReport("the Library folder changed during the check") if changed else report
    except sqlite3.Error as err:
        return _HoldReport(f"the library database cannot be read: {err}")
    except UnsafeLocalPathError as err:
        return _HoldReport(str(err))
    except OSError as err:
        return _HoldReport(f"{err.strerror or err}" + (f": {err.filename}" if err.filename else ""))


def _shutdown_warning(remaining, where):
    images = "image" if remaining == 1 else "images"
    return f"Stopped early: Home Assistant is shutting down; {remaining} {images} left {where}."


class ContentCurator:
    def __init__(self, hass, entry, api: SamsungFrameClient | None):
        self.hass = hass
        self.entry = entry
        self.api = api
        self._library_entry = library_entry(hass)
        self._library_runtime = library_runtime(hass)
        self._primary = getattr(self._library_runtime, "primary", None)
        options = self._options()
        self._inbox_dir = options.get(CONF_INBOX_DIR) or DEFAULT_INBOX_DIR
        self._library_dir = options.get(CONF_LIBRARY_DIR) or DEFAULT_LIBRARY_DIR
        self._evidence: _CoordinationEvidence | None = None

    def _primary_is_current(self) -> bool:
        """Revalidate the Primary and its folders after the curator lock admits work."""
        entry = library_entry(self.hass)
        runtime = library_runtime(self.hass)
        if entry is not self._library_entry or runtime is not self._library_runtime:
            return False
        if entry is None:
            # Before the Library entry existed, the frame supplied the paths.
            return True
        return (
            entry.state is ConfigEntryState.LOADED
            and entry.data.get(CONF_ROLE) == ROLE_PRIMARY
            and getattr(entry, "runtime_data", None) is runtime
            and self._primary is not None
            and runtime.primary is self._primary
            and not runtime.retiring
            and (self._inbox_dir, self._library_dir) == (self._primary.inbox_dir, self._primary.library_dir)
            and self._inbox_dir == (entry.options.get(CONF_INBOX_DIR) or DEFAULT_INBOX_DIR)
            and self._library_dir == (entry.options.get(CONF_LIBRARY_DIR) or DEFAULT_LIBRARY_DIR)
        )

    def _options(self):
        """AI and folder options: the library entry's, else the frame's own.

        The frame fallback covers frames from before the library entry.
        """
        library = library_entry(self.hass)
        return library.options if library is not None else self.entry.options

    def _configured_provider(self) -> tuple[AIProviderSpec | None, str, str]:
        """Return provider spec, matching credential and model atomically."""
        options = self._options()
        provider = options.get(
            CONF_AI_PROVIDER,
            "gemini",
        ).lower()
        spec = get_provider_spec(provider)
        if spec is None:
            return None, "", ""
        api_key = options.get(spec.credential_option, "")
        model = options.get(spec.model_option, "") or options.get(CONF_AI_MODEL, "") or spec.default_model
        return spec, api_key, model

    def _build_analyzer(self):
        """Build the AI analyzer for the configured provider.

        Returns ``(analyzer, api_key, error)`` from one options snapshot.
        """
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        if self._options().get(CONF_AI_PROVIDER) == AI_PROVIDER_NONE:
            return None, "", None
        spec, api_key, model = self._configured_provider()
        if spec is None:
            return None, "", "Unsupported AI provider configured."
        if not api_key:
            return (
                None,
                "",
                (f"No {spec.display_name} API key configured. Add it in Settings > Devices & services > Frame Curator > Frame Curator library > Configure."),
            )
        analyzer, error = create_analyzer(
            spec.key,
            model=model,
            session=async_get_clientsession(self.hass),
        )
        return analyzer, api_key, error

    async def _async_inbox_folder_error(self) -> str | None:
        try:
            overlaps = await self.hass.async_add_executor_job(
                library_folders_overlap, self._library_dir, self._inbox_dir,
            )
        except (OSError, RuntimeError, ValueError) as err:
            _LOGGER.warning("Could not check the Inbox and Library folders: %s", err)
            return "Could not check the Inbox and Library folders."
        if overlaps:
            return "The Inbox and Library folders must not overlap."
        return None

    async def async_process_inbox(self):
        """Serialize and process all images in the inbox."""
        if error := await self._async_inbox_folder_error():
            return {"count": 0, "skipped": 0, "error": error}
        if enrolled_writes_required(self.hass):
            return await self._enrolled_imports().async_process()
        stale = {"count": 0, "skipped": 0, "error": _PRIMARY_CHANGED}
        return await self._async_with_inbox_coordination("Process Inbox", stale, self._async_process_inbox_locked)

    async def async_process_reserved_inbox(self, inventory):
        """Run the optional, exact-inventory importer for an enrolled caller."""
        from .reserved_inbox import async_process_reserved_inbox

        return await async_process_reserved_inbox(self, inventory)

    async def async_handoff_inbox(
        self, operation_id, expected_generation, inbox, library, additions, *, library_limit, publish, authorize,
    ):
        """Publish and transfer one exact Inbox batch through the enrolled writer."""
        from .inbox_handoff import async_handoff_inbox

        return await async_handoff_inbox(
            self, operation_id, expected_generation, inbox, library, additions,
            library_limit=library_limit, publish=publish, authorize=authorize,
        )

    async def async_inbox_handoff_receipt(self, operation_id):
        """Read historical evidence without repeating an operation."""
        from .inbox_handoff import async_inbox_handoff_receipt

        return await async_inbox_handoff_receipt(self, operation_id)

    async def _async_enrolled_inbox_imports(self):
        """Check the media folders before admitting a reserved Inbox write."""
        if error := await self._async_inbox_folder_error():
            raise WriterBlocked(error)
        return self._enrolled_imports()

    def _enrolled_imports(self):
        from .primary_imports import EnrolledImports

        writer = getattr(self._primary, "writer", None)
        if (writer is None or not self._primary_is_current()
                or (self.api is not None and self.api.local_db_path != self._primary.db_path)):
            raise WriterBlocked("Primary import runtime is no longer current")
        return EnrolledImports(self, writer)

    async def _async_with_inbox_coordination(self, action, stale, work, *args):
        refuse_uncovered_write(self.hass, action)
        require_local_fence(self.hass)
        lock = _curator_lock(self.hass)
        if lock.locked():
            _, gate, options = self._coordination_settings()
            if gate is not None or CONF_INBOX_COORDINATION_DIR in options:
                raise CoordinationBlocked("busy")
        async with lock:
            refuse_uncovered_write(self.hass, action)
            # A request queued before opt-in still sees the current gate.
            if not self._primary_is_current():
                _, gate, options = self._coordination_settings()
                if gate is not None or CONF_INBOX_COORDINATION_DIR in options:
                    raise CoordinationBlocked("unavailable")
                return stale
            return await self._async_run_inbox_work(action, work, *args)

    def _coordination_settings(self):
        primary = getattr(library_runtime(self.hass), "primary", None)
        gate = getattr(primary, "inbox_coordination", None)
        return primary, gate, self._options()

    async def _async_run_inbox_work(self, action, work, *args):
        require_local_fence(self.hass)
        primary, gate, options = self._coordination_settings()
        if CONF_INBOX_COORDINATION_DIR not in options and gate is None:
            return await work(*args)
        if self.hass.is_stopping:
            raise CoordinationBlocked("shutting-down")
        if (gate is None or CONF_INBOX_COORDINATION_DIR not in options
                or gate.path != options[CONF_INBOX_COORDINATION_DIR]
                or getattr(self.api, "local_db_path", primary.db_path) != primary.db_path
                or (self._inbox_dir, self._library_dir) != (primary.inbox_dir, primary.library_dir)):
            raise CoordinationBlocked("unavailable")

        roots = (self._inbox_dir, self._library_dir)
        evidence = _CoordinationEvidence()

        async def guarded_work(effects):
            try:
                try:
                    await async_executor_job(self.hass, evidence.check_roots, self.hass, roots, False)
                except _UnresolvedImportClaims:
                    await self._async_check_hold(held=False)  # It removes leftovers that nobody needs.
                    await async_executor_job(self.hass, evidence.check_roots, self.hass, roots, False)
            except _UnresolvedImportClaims as err:
                raise CoordinationBlocked("unavailable", detail=str(err)) from err
            except (OSError, UnsafeLocalPathError, RuntimeError) as err:
                raise CoordinationBlocked("unavailable") from err
            self._issue(ISSUE_IMPORT_HOLD, None)
            gate.reported = None
            evidence.effects = effects
            return await work(*args)

        async def verify():
            if not evidence.certain:
                return False
            if evidence.expected_paths is not None:
                actual = Counter(await self.api.async_get_local_art_paths())
                if actual != evidence.expected_paths:
                    return False
            for db_key, expected in evidence.committed.items():
                specified = await self.api.async_get_local_art_specified_tags(db_key)
                if specified is None or known_tags([specified]) != expected:
                    return False
            await async_executor_job(self.hass, evidence.check_files, self.hass, roots)
            return True

        self._evidence = evidence
        try:
            return await gate.async_run(roots, guarded_work, verify, action, recover=self._async_check_hold)
        except FinalizationError:
            self._issue(ISSUE_IMPORT_HOLD, {"details": _READY_WRITE_FAILED})
            raise
        finally:
            self._evidence = None

    async def _async_check_hold(self, *, held=True) -> bool:
        """Whether a found hold can be cleared. If not, a repair issue says why."""
        gate = self._primary.inbox_coordination
        try:
            report = await async_run_library_job(
                self.hass, _check_hold, self.hass, self._inbox_dir, self._library_dir, self._primary.db_path,
                not held,  # Only private folders stop an action beside a ready gate.
            )
        except Exception:  # A stuck hold must always be visible.
            _LOGGER.exception("Import check: unexpected error")
            report = _HoldReport("an unexpected error; the Home Assistant log has the details")
        if report.clean:
            if held:
                _LOGGER.warning("Import check: the Library folder and the library agree")
            return True
        full = _hold_details(report, None)
        if full != gate.reported:
            _LOGGER.warning("Import check: photo imports stay paused.\n%s", full)
            gate.reported = full
        self._issue(ISSUE_IMPORT_HOLD, {"details": _hold_details(report)})
        return False

    async def async_check_import_hold(self) -> None:
        """Run only the hold check, under the locks of an import."""
        await self._async_with_inbox_coordination("Import check", None, asyncio.sleep, 0)

    @property
    def _effects(self):
        return self._evidence.effects if self._evidence is not None else None

    @property
    def _ignored_tag_files(self) -> set[Path] | None:
        return self._evidence.ignored if self._evidence is not None else None

    @property
    def _effect_count(self):
        return self._effects.count if self._effects is not None else 0

    def _mark_unconfirmed(self, before=0):
        if self._effect_count > before:
            self._evidence.certain = False

    async def _async_note_cleanup(self, *paths: Path) -> None:
        """Stop the batch after this photo if its cleanup left something behind."""
        def left():
            try:
                self._evidence.check_roots(self.hass, (self._inbox_dir, self._library_dir), False)
                return any(_duplicate_sidecar_version(path) is not None for path in paths)
            except (OSError, UnsafeLocalPathError, RuntimeError):
                return True

        self._evidence.stop = await async_executor_job(self.hass, left)

    async def _async_sync_db_write(self, write, *args, **kwargs):
        """Own a SQLite write and check whether a failed call could have committed."""
        effects = self._effects
        if effects is None:
            return await async_wait_for_library_job(asyncio.create_task(write(*args, **kwargs)))

        def versions():
            path = self.api.local_db_path
            result = []
            for suffix in ("", "-journal", "-wal", "-shm"):
                try:
                    info = os.stat(f"{path}{suffix}", follow_symlinks=False)
                except FileNotFoundError:
                    result.append(None)
                else:
                    result.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
            return result

        before = await async_executor_job(self.hass, versions)
        await async_executor_job(self.hass, effects.begin)
        try:
            result = await async_wait_for_library_job(asyncio.create_task(write(*args, **kwargs)))
        except BaseException:
            # Compare nanosecond metadata, without access times. Treat an
            # unavailable readback as a possible commit.
            try:
                if await async_executor_job(self.hass, versions) != before:
                    effects.record()
            except BaseException:
                effects.record()
            raise
        effects.record()
        return result

    async def _async_end_library_rebuild(self) -> None:
        try:
            if await self.api.async_library_rebuild_pending():
                await self._async_sync_db_write(self.api.async_end_library_rebuild)
        except CoordinationBlocked:
            raise
        except Exception as err:  # noqa: BLE001 - the sync itself is done; the next one tries again
            _LOGGER.warning("Sync Library: Could not end the rebuild after a purge: %s", err)

    async def _async_require_committed_tags(self, path, tag_file):
        """Keep the sidecar until a fresh read confirms its exact row."""
        if self._evidence is not None:
            expected = known_tags(tag_file.tags) if tag_file is not None else set()
            observed = await self.api.async_get_local_art_specified_tags(str(path))
            if observed is None or known_tags([observed]) != expected:
                raise OSError("The registered row did not confirm the specified tags")

    async def _async_process_inbox_locked(self):
        """Process all images in the inbox."""
        analyzer, api_key, analyzer_err = self._build_analyzer()
        if analyzer_err:
            _LOGGER.warning("Process Inbox: %s", analyzer_err)
            return {"count": 0, "error": analyzer_err}

        # Scan inbox (Moved to executor)
        def _list_files():
            inbox_dir = ensure_allowed_local_path(self.hass, self._inbox_dir)
            library_dir = ensure_allowed_local_path(self.hass, self._library_dir)
            inbox_dir.mkdir(parents=True, exist_ok=True)
            library_dir.mkdir(parents=True, exist_ok=True)
            files: list[Path] = []
            for entry in library_image_files(inbox_dir):
                try:
                    candidate = ensure_allowed_local_path(self.hass, entry)
                except UnsafeLocalPathError:
                    _LOGGER.warning("Process Inbox: Skipping out-of-root image")
                    continue
                if (self._evidence is None or candidate.parent == inbox_dir) and candidate.is_file():
                    files.append(candidate)
            return library_dir, files

        try:
            library_dir, files = await async_run_library_job(self.hass, _list_files)
        except Exception as e:
            self._mark_unconfirmed()
            _LOGGER.error("Process Inbox: Failed to scan inbox folder '%s': %s", self._inbox_dir, e)
            return {"count": 0, "error": f"Inbox scan failed: {e}"}

        if not files:
            _LOGGER.info("Process Inbox: Inbox folder '%s' is empty. Nothing to process.", self._inbox_dir)
            return {"count": 0}

        try:
            reserved_names = await self.api.async_get_reserved_local_art_names()
            db_path = getattr(self.api, "local_db_path", None)
            candidates = await async_run_library_job(
                self.hass, _snapshot_inbox_candidates, self.hass, db_path, library_dir,
            )
        except Exception as err:
            _LOGGER.error("Process Inbox: Could not inspect registered library images: %s", err)
            return {"count": 0, "error": "Could not read registered library names. Nothing was moved."}

        _LOGGER.info("Process Inbox: Found %d images in '%s'. Processing images...", len(files), self._inbox_dir)

        processed_count = 0
        merged_duplicates = 0
        skipped_count = 0
        failures = AnalysisFailures("Process Inbox")
        limits = _analyzer_limits(analyzer)
        remaining = unreached = 0

        for index, source_path in enumerate(files):
            if self._evidence is not None and self.hass.is_stopping:
                remaining = len(files) - index
                break
            if self._evidence is not None and (self._evidence.stop or not self._evidence.certain):
                unreached = len(files) - index
                break
            filename = source_path.name

            # Validate the original and check for duplicates before any AI call.
            try:
                image, tag_file = await async_executor_job(
                    self.hass, _read_import_pair, self.hass, source_path, "Process Inbox", self._ignored_tag_files
                )
                if await self._async_merge_inbox_duplicate(db_path, candidates, source_path, image, tag_file):
                    processed_count += 1
                    merged_duplicates += 1
                    failures.reset_streak()
                    continue
                result = {}
                if analyzer is not None:
                    payload = await async_executor_job(self.hass, _ai_payload, image.original, limits)
                    result = await async_analyze_tags(analyzer, payload, api_key)

                if "error" in result:
                    skipped_count += 1
                    if failures.record(filename, result):
                        break
                    continue
                failures.reset_streak()

            except CoordinationBlocked:
                raise
            except Exception as e:
                _LOGGER.error("Process Inbox: Failed to process '%s': %s", filename, e)
                skipped_count += 1
                continue

            _LOGGER.info("Process Inbox: validated '%s' (cloud tagging=%s)", filename, analyzer is not None)
            operation = asyncio.create_task(
                self._async_import_inbox_pair(source_path, library_dir, image, tag_file, result, analyzer is not None, reserved_names),
                name=f"Frame Curator inbox import: {filename}",
            )
            saved = await async_wait_for_library_job(operation)
            if saved is None:
                skipped_count += 1
            else:
                if db_path is not None:
                    path, version = saved
                    candidates.setdefault(version.st_size, {})[path] = version
                processed_count += 1

        _LOGGER.info(
            "Process Inbox: Finished. Processed: %d, Merged duplicates: %d, Skipped: %d, Total: %d",
            processed_count, merged_duplicates, skipped_count, len(files),
        )
        summary = {"count": processed_count, "skipped": skipped_count}
        if merged_duplicates:
            summary["merged_duplicates"] = merged_duplicates
        if remaining:
            summary["warning"] = _shutdown_warning(remaining, "in the Inbox")
        if unreached:
            summary["warning"] = (
                f"Stopped after a step that could not be confirmed. Photos left in the Inbox for the next run: {unreached}."
            )
            _LOGGER.warning("Process Inbox: %s", summary["warning"])
        failures.add_to_summary(summary)
        return summary

    async def _async_merge_inbox_duplicate(self, db_path, candidates, source, image, tag_file):
        if not candidates:
            return False
        match = await async_run_library_job(self.hass, _find_inbox_duplicate, self.hass, candidates, source, image)
        if match is None:
            return False
        before = self._effect_count
        try:
            merged = await async_run_library_job(
                self.hass, partial(_merge_inbox_duplicate, effects=self._effects),
                self.hass, lambda *, write: metadata_connection(db_path, "rw" if write else "ro"),
                match, source, image, tag_file,
            )
        except Exception:
            self._mark_unconfirmed(before)
            raise
        if self._evidence is not None:
            self._evidence.record_duplicate(merged)
            await self._async_note_cleanup(*merged.absent)
        self._request_duplicate_export(merged)
        return True

    def _request_duplicate_export(self, merged: _MergedInboxDuplicate) -> None:
        if merged.changed and self._primary_is_current() and (exporter := getattr(self._primary, "exporter", None)):
            exporter.async_request()

    async def _async_import_inbox_pair(
        self, source: Path, library: Path, image: ValidatedImage, tag_file: TagFile | None,
        result: dict, ai_succeeded: bool, reserved_names: set[str],
    ) -> tuple[Path, os.stat_result] | None:
        """Move and register one validated image, then resolve its file claims."""
        before = self._effect_count
        move = _move_import_pair
        if self._effects is not None:
            move = partial(move, effects=self._effects)
        try:
            tags = ",".join(result.get("tags", []))
            pending = await async_run_library_job(
                self.hass, move, self.hass, source, library, image, tag_file, reserved_names,
            )
        except CoordinationBlocked:
            raise
        except _IncompleteCopyError as err:
            _LOGGER.warning("Process Inbox: Skipped '%s'. Its original stays in the Inbox: %s", source.name, err)
            return None
        except Exception as err:
            self._mark_unconfirmed(before)
            _LOGGER.error("Process Inbox: Failed to move '%s': %s", source.name, err)
            return None

        try:
            await self.api.async_add_local_art(
                file_path=str(pending.dest),
                tags=tags,
                description=result.get("description", ""),
                width=image.width,
                height=image.height,
                file_size=image.file_size,
                focus=result.get("focus"),
                specified_tags=",".join(tag_file.tags) if tag_file is not None else "",
                ai_succeeded=ai_succeeded,
                insert_only=True,
            )
            await self._async_require_committed_tags(pending.dest, tag_file)
        except LocalArtConflictError as err:
            self._mark_unconfirmed()
            await async_run_library_job(self.hass, _rollback_inbox_import, self.hass, pending)
            _LOGGER.warning("Process Inbox: Registration conflict for '%s': %s", source.name, err)
            reserved_names.add(pending.dest.name.casefold())
            return None
        except asyncio.CancelledError:
            # The registration can cancel before or after commit. Leave a
            # single recoverable library pair for Sync Library in both cases.
            await async_run_library_job(self.hass, _finish_inbox_import, self.hass, pending, False)
            raise
        except Exception as err:
            self._mark_unconfirmed()
            await async_run_library_job(self.hass, _finish_inbox_import, self.hass, pending, False)
            recovery = (
                "Reconcile the files and database before retrying."
                if self._evidence is not None else "Run 'Sync Library' to recover this image."
            )
            _LOGGER.error(
                "Process Inbox: File moved to '%s' but failed to save metadata to DB: %s. %s",
                pending.dest,
                err,
                recovery,
            )
            return None

        reserved_names.add(pending.dest.name.casefold())
        await async_run_library_job(self.hass, _finish_inbox_import, self.hass, pending, True)
        if self._evidence is not None:
            self._evidence.record_commit(pending.dest, tag_file)
            self._evidence.absent.update((source, tag_file_path(source)))
            await self._async_note_cleanup(
                source, *((tag_file_path(source), tag_file_path(pending.dest)) if tag_file else ()),
            )
        await async_index_new_file(self.hass, str(pending.dest))
        return pending.dest, pending.created[pending.dest].version

    async def async_sync_library(self, confirm_bulk_delete: bool = False):
        """Serialize a full library reconciliation."""
        if enrolled_writes_required(self.hass):
            return await self._enrolled_imports().async_sync(confirm_bulk_delete)
        stale = {"added": 0, "skipped": 0, "error": _PRIMARY_CHANGED}
        return await self._async_with_inbox_coordination("Sync Library", stale, self._async_sync_library_locked, confirm_bulk_delete)

    def _library_readable(self) -> str | None:
        """Blocking: return why the library directory cannot be trusted, or None."""
        try:
            return library_unreadable_reason(self.hass, self._library_dir)
        except OSError as err:
            return f"the folder cannot be read: {err.strerror or err}"

    def _is_stale(self, raw_path: str) -> bool:
        """Blocking: whether an entry's file is not found or its path is not allowed.

        Any other read error proves nothing. Path.is_file() hides those since
        Python 3.14, so an offline share would look like deleted photos.
        """
        try:
            ensure_allowed_local_path(self.hass, raw_path).stat()
        except (UnsafeLocalPathError, FileNotFoundError):
            return True
        except OSError as err:
            _LOGGER.warning("Sync Library: Could not check '%s'; kept its entry: %s", os.path.basename(raw_path), err)
        return False

    async def _async_clean_registered_tag_file(self, image: Path, db_path: str, version: os.stat_result) -> None:
        """Finish an interrupted cleanup only when the row already has the tags."""
        def require_registered_image():
            registered = ensure_allowed_local_path(self.hass, db_path)
            _require_current_file(self.hass, image, version)
            if registered != image and not _is_registered_image_alias(image, registered, version):
                raise _ImportFileChangedError("The registered path no longer aliases this directory entry")

        def read_leftover():
            require_registered_image()
            return _load_import_tags(self.hass, image, "Sync Library")

        def consume_leftover(tag_file):
            require_registered_image()
            _consume_tag_file(self.hass, image, tag_file, "Sync Library", effects=self._effects)

        before = self._effect_count
        try:
            tag_file = await async_executor_job(self.hass, read_leftover)
            if tag_file is None:
                return
            specified = await self.api.async_get_local_art_specified_tags(db_path)
            if specified is not None and known_tags([specified]).issuperset(known_tags(tag_file.tags)):
                await async_run_library_job(self.hass, consume_leftover, tag_file)
                if self._effect_count > before:
                    self._evidence.committed[db_path] = frozenset(known_tags([specified]))
                    self._evidence.absent.add(tag_file_path(image))
            else:
                _LOGGER.warning("Sync Library: Kept tag file for '%s': tags do not match the registered specified tags", image.name)
        except (OSError, UnsafeLocalPathError) as err:
            self._mark_unconfirmed(before)
            _LOGGER.warning("Sync Library: Kept tag file for '%s': %s", image.name, err)

    def _issue(self, issue_id: str, placeholders: dict[str, str] | None) -> None:
        """Raise (placeholders given) or clear a repair issue."""
        if placeholders is None:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=issue_id,
            translation_placeholders=placeholders,
        )

    def _library_unusable(self, reason: str, duplicates_removed: int = 0, stale_removed: int = 0) -> dict:
        """Stop Sync Library at a folder it cannot trust, and report what it already changed."""
        _LOGGER.error("Sync Library: Stopped; library folder %s is unusable: %s", self._library_dir, reason)
        self._issue(ISSUE_LIBRARY_UNREADABLE, {"path": str(self._library_dir), "reason": reason})
        removed = f"the sync stopped early ({stale_removed} stale and {duplicates_removed} duplicate entries removed)"
        outcome = removed if duplicates_removed or stale_removed else "nothing was changed"
        return {
            "added": 0,
            "skipped": 0,
            "stale_removed": stale_removed,
            "duplicates_removed": duplicates_removed,
            "error": f"Library folder {self._library_dir} is unusable ({reason}); {outcome}.",
        }

    async def _async_sync_library_locked(self, confirm_bulk_delete: bool = False):
        """Full bidirectional sync: remove stale entries, deduplicate, and add untracked files."""
        _LOGGER.info("Sync Library: Starting full sync...")

        # ── Guard: never act on a library folder we cannot see ─────────
        unreadable = await async_executor_job(self.hass, self._library_readable)
        if unreadable is not None:
            return self._library_unusable(unreadable)
        self._issue(ISSUE_LIBRARY_UNREADABLE, None)

        try:
            raw_paths = await self.api.async_get_local_art_paths()
            db_paths = dict.fromkeys(raw_paths)
        except Exception as err:
            _LOGGER.error("Sync Library: Could not read registered image paths: %s", err)
            return {
                "added": 0,
                "skipped": 0,
                "stale_removed": 0,
                "duplicates_removed": 0,
                "error": "Could not read registered image paths. Nothing was changed.",
            }

        # ── Phase 1: Remove duplicates ──────────────────────────────────
        if self._evidence is not None:
            self._evidence.expected_paths = Counter(raw_paths)
        dupes_removed = 0
        try:
            if self._evidence is None or (len(db_paths) != len(raw_paths) and not self.hass.is_stopping):
                dupes_removed = await self._async_sync_db_write(self.api.async_remove_duplicate_local_art)
                if self._evidence is not None:
                    self._evidence.expected_paths = dict.fromkeys(db_paths, 1)
        except CoordinationBlocked:
            raise
        except Exception:
            self._mark_unconfirmed()
            return {
                "added": 0,
                "skipped": 0,
                "stale_removed": 0,
                "duplicates_removed": 0,
                "error": "Could not remove duplicate library entries. See the log for details.",
            }
        if dupes_removed > 0:
            _LOGGER.info("Sync Library: Removed %d duplicate DB entries.", dupes_removed)

        # ── Phase 2: Remove stale entries (in DB but not on disk) ───────
        stale_count = 0

        def _check_stale():
            """Return list of DB paths whose files no longer exist on disk."""
            stale = [raw_path for raw_path in db_paths if self._is_stale(raw_path)]
            # A share that was unmounted during the scan has no files either.
            return stale, self._library_readable() if stale else None

        stale_paths, unreadable = await async_executor_job(self.hass, _check_stale)
        if unreadable is not None:
            return self._library_unusable(unreadable, dupes_removed)
        stale_blocked = 0
        total = len(db_paths)
        if stale_paths and not confirm_bulk_delete and (
            len(stale_paths) > BULK_DELETE_MAX_ROWS
            or len(stale_paths) > total * BULK_DELETE_MAX_FRACTION
        ):
            stale_blocked = len(stale_paths)
            _LOGGER.warning(
                "Sync Library: %d of %d entries have no file; refusing to delete that many "
                "without confirm_bulk_delete",
                stale_blocked,
                total,
            )
            self._issue(ISSUE_BULK_DELETE_BLOCKED, {"count": str(stale_blocked), "total": str(total)})
            stale_paths = []
        else:
            self._issue(ISSUE_BULK_DELETE_BLOCKED, None)

        def _confirm_stale(raw_path):
            """Look at the file, the folder and the file again. A share can come back or drop at any time."""
            nonlocal unreadable
            stale = self._is_stale(raw_path)
            unreadable = self._library_readable()
            return stale and unreadable is None and self._is_stale(raw_path)

        remaining = 0
        for index, path in enumerate(stale_paths):
            if self._evidence is not None and self.hass.is_stopping:
                remaining += len(stale_paths) - index
                break
            before = self._effect_count
            try:
                removed = await self._async_sync_db_write(
                    self.api.async_remove_local_art_by_path, path, partial(_confirm_stale, path),
                )
            except CoordinationBlocked:
                raise
            except Exception:
                self._mark_unconfirmed(before)
                return {
                    "added": 0,
                    "skipped": 0,
                    "stale_removed": stale_count,
                    "duplicates_removed": dupes_removed,
                    "error": "Could not remove a stale library entry. See the log for details.",
                }
            if removed is None:
                if self._effects is not None:
                    self._effects.discard_attempt()
                if unreadable is not None:
                    return self._library_unusable(unreadable, dupes_removed, stale_count)
            elif removed:
                stale_count += 1
                del db_paths[path]
                if self._evidence is not None:
                    del self._evidence.expected_paths[path]
                    self._evidence.removed.add(path)
                _LOGGER.info("Sync Library: Removed stale entry (file missing): %s", os.path.basename(path))
            else:
                self._mark_unconfirmed()

        if stale_count > 0:
            _LOGGER.info("Sync Library: Cleaned up %d stale DB entries.", stale_count)

        # ── Phase 3: Add untracked files (on disk but not in DB) ────────
        analyzer, api_key, analyzer_err = self._build_analyzer()
        cut_short = False  # not every file was tried

        def _get_disk_files():
            library_dir = ensure_allowed_local_path(self.hass, self._library_dir)
            tracked_paths = {}
            case_variants = {}
            for raw_path in db_paths:
                try:
                    path = ensure_allowed_local_path(self.hass, raw_path)
                except UnsafeLocalPathError:
                    continue
                tracked_paths[path] = raw_path
                case_variants.setdefault(str(path).casefold(), []).append(path)
            missing = []
            leftovers = {}
            observed_registered = {}
            for entry in library_image_files(library_dir):
                try:
                    candidate = ensure_allowed_local_path(self.hass, entry)
                    version = candidate.lstat()
                except UnsafeLocalPathError:
                    _LOGGER.warning("Sync Library: Skipping out-of-root image")
                    continue
                except OSError as err:
                    _LOGGER.warning("Sync Library: Could not inspect '%s': %s", entry.name, err)
                    continue
                if self._evidence is not None and candidate.parent != library_dir:
                    continue
                if not stat.S_ISREG(version.st_mode):
                    continue
                db_path = tracked_paths.get(candidate)
                variants = tuple(case_variants.get(str(candidate).casefold(), ()))
                if db_path is None:
                    try:
                        for path in variants:
                            if _is_registered_image_alias(candidate, path, version, observed_registered.get(path)):
                                db_path = tracked_paths[path]
                                break
                    except OSError as err:
                        _LOGGER.warning("Sync Library: Could not compare '%s' with registered paths: %s", candidate.name, err)
                        continue
                else:
                    observed_registered[candidate] = version
                if db_path is None:
                    missing.append((candidate, version, variants))
                elif os.path.lexists(tag_file_path(candidate)):
                    leftovers[candidate] = (db_path, version)
            return missing, leftovers

        try:
            missing_files, leftovers = await async_executor_job(self.hass, _get_disk_files)
        except UnsafeLocalPathError as err:
            self._mark_unconfirmed()
            _LOGGER.error("Sync Library: Rejected library directory: %s", err)
            missing_files, leftovers = [], {}
            cut_short = True
        except OSError as err:
            return self._library_unusable(
                f"the folder cannot be read: {err.strerror or err}", dupes_removed, stale_count,
            )
        for index, (image_path, (db_path, version)) in enumerate(leftovers.items()):
            if self._evidence is not None and self.hass.is_stopping:
                remaining += len(leftovers) - index
                break
            await self._async_clean_registered_tag_file(image_path, db_path, version)
        added_count = 0
        skipped_count = 0
        failures = AnalysisFailures("Sync Library")

        if missing_files and analyzer_err:
            cut_short = True
            _LOGGER.warning(
                "Sync Library: Found %d untracked images but the AI analyzer is unavailable: %s "
                "Stale/duplicate cleanup was completed, but new images cannot be tagged.",
                len(missing_files),
                analyzer_err,
            )
        elif missing_files:
            _LOGGER.info("Sync Library: Found %d untracked images. Processing images...", len(missing_files))
            limits = _analyzer_limits(analyzer)

            for index, (path, version, variants) in enumerate(missing_files):
                if self._evidence is not None and self.hass.is_stopping:
                    remaining += len(missing_files) - index
                    break
                registration_attempted = False
                before = self._effect_count
                try:
                    image, tag_file = await async_executor_job(
                        self.hass, _read_sync_import_pair, self.hass, path, version, variants,
                        self._ignored_tag_files,
                    )

                    result = {}
                    if analyzer is not None:
                        payload = await async_executor_job(self.hass, _ai_payload, image.original, limits)
                        result = await async_analyze_tags(analyzer, payload, api_key)
                    if "error" in result:
                        skipped_count += 1
                        if failures.record(path.name, result):
                            cut_short = True
                            break
                        continue
                    failures.reset_streak()

                    tags = ",".join(result.get("tags", []))
                    description = result.get("description", "")

                    await async_executor_job(self.hass, _check_sync_import_pair, self.hass, path, image, tag_file, variants)
                    registration_attempted = True
                    await self._async_sync_db_write(
                        self.api.async_add_local_art,
                        file_path=str(path),
                        tags=tags,
                        description=description,
                        width=image.width,
                        height=image.height,
                        file_size=image.file_size,
                        focus=result.get("focus"),
                        specified_tags=",".join(tag_file.tags) if tag_file is not None else "",
                        ai_succeeded=analyzer is not None,
                        insert_only=True,
                        from_library_sync=True,
                    )
                    await self._async_require_committed_tags(path, tag_file)
                    added_count += 1
                    _LOGGER.info("Sync Library: Added '%s' -> Tags: %s", os.path.basename(path), tags)
                    await async_run_library_job(
                        self.hass, _consume_tag_file, self.hass, path, tag_file, "Sync Library"
                    )
                    if self._evidence is not None:
                        self._evidence.record_commit(path, tag_file)
                    await async_wait_for_library_job(asyncio.create_task(async_index_new_file(self.hass, str(path))))
                except CoordinationBlocked:
                    raise
                except Exception as e:
                    if registration_attempted:
                        self._mark_unconfirmed(before)
                    skipped_count += 1
                    _LOGGER.error("Sync Library: Failed to process '%s': %s", os.path.basename(path), e)

        _LOGGER.info(
            "Sync Library: Finished. Added: %d, Stale removed: %d, Duplicates removed: %d", added_count, stale_count, dupes_removed
        )
        # After a purge: over when nothing is left that this run could register.
        if not cut_short and not remaining and (not skipped_count or not added_count):
            await self._async_end_library_rebuild()
        summary = {
            "added": added_count,
            "skipped": skipped_count,
            "stale_removed": stale_count,
            "duplicates_removed": dupes_removed,
        }
        warnings = []
        if remaining:
            warnings.append(_shutdown_warning(remaining, "to reconcile"))
        if stale_blocked:
            summary["stale_blocked"] = stale_blocked
            warnings.append(
                f"{stale_blocked} entries without a file were kept; "
                "run again with confirm_bulk_delete to remove them."
            )
        if analyzer_err and missing_files:
            warnings.append(analyzer_err)
        if warnings:
            summary["warning"] = " ".join(warnings)
        failures.add_to_summary(summary)
        return summary

    async def async_tag_untagged(self):
        """Classify registered images the AI has not seen; never move files."""
        if enrolled_writes_required(self.hass):
            primary = self._primary
            if primary is not None and primary.writer is not None and self._primary_is_current():
                return await self._async_tag_rows(primary)
            refuse_uncovered_write(self.hass, "Tag Untagged")
        async with _curator_lock(self.hass):
            refuse_uncovered_write(self.hass, "Tag Untagged")
            if not self._primary_is_current():
                return {"tagged": 0, "skipped": 0, "error": _PRIMARY_CHANGED}
            return await self._async_tag_rows(None)

    async def _async_tag_rows(self, primary):
        provider = self._configured_provider()
        analyzer, api_key, error = self._build_analyzer()
        summary = {"tagged": 0, "skipped": 0}
        if error or analyzer is None:
            summary["error"] = error or "Select an AI provider and configure its API key before tagging."
            return summary
        limits = _analyzer_limits(analyzer)
        executor = self.hass.async_add_executor_job
        failures = AnalysisFailures("Tag Untagged")

        def current():
            if primary is not None:
                try:
                    primary.writer._require_current()
                except ServiceValidationError:
                    return False
            return self._primary_is_current() and provider == self._configured_provider()

        rows = (
            await executor(_untagged_names, primary.db_path) if primary is not None
            else await self.api.async_get_untagged_local_art_paths()
        )
        for item in rows:
            name = item
            try:
                if primary is None:
                    path = Path(item)
                else:
                    if not current():
                        summary["error"] = _PRIMARY_CHANGED
                        break
                    media = await executor(read_media_row, primary, item)
                    if media is None or media.row["ai_tagged_at"] is not None:
                        summary["skipped"] += 1
                        continue
                    path = media.path
                name = path.name
                image = await executor(_read_library_image, self.hass, path)
                payload = await executor(_ai_payload, image.original, limits)
                if primary is not None:
                    if not current():
                        summary["error"] = _PRIMARY_CHANGED
                        break
                    if not same_file_version(image.version, media.version):
                        summary["skipped"] += 1
                        continue
                result = await async_analyze_tags(analyzer, payload, api_key)
                if "error" in result:
                    summary["skipped"] += 1
                    if failures.record(name, result):
                        break
                    continue
                failures.reset_streak()
                tags = ",".join(result.get("tags", []))
                description, focus = result.get("description", ""), result.get("focus")
                if primary is not None:
                    tagged = await async_commit_row(
                        primary, media, _tag_media, tags, description, focus,
                        current=current,
                    )
                else:
                    tagged = await async_wait_for_library_job(asyncio.create_task(self.api.async_tag_local_art(
                        item, tags, description, focus=focus,
                    )))
                summary["tagged" if tagged else "skipped"] += 1
            except WriterUncertain:
                raise
            except Exception as err:  # noqa: BLE001
                # Do not expose provider payloads or credentials in errors.
                _LOGGER.warning("Tag Untagged: Could not process '%s' (%s)", name, type(err).__name__)
                summary["skipped"] += 1
        failures.add_to_summary(summary)
        return summary
