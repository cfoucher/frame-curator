"""Trusted local-file helpers for artwork exposed through Home Assistant."""

from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


NO_IMAGES_REASON = "the folder holds no images"


class UnsafeLocalPathError(ValueError):
    """Raised when a local artwork path leaves the configured trust boundary."""


class LocalFileTooLargeError(ValueError):
    """A local read exceeded its byte limit."""


def _canonical(path: str | os.PathLike[str]) -> Path:
    """Return a normalized path with existing symlinks resolved."""
    return Path(path).expanduser().resolve(strict=False)


def library_folders_overlap(library_dir: str, inbox_dir: str) -> bool:
    """Check equality, nesting, and aliases of existing media folders."""
    library, inbox = _canonical(library_dir), _canonical(inbox_dir)
    if library.is_relative_to(inbox) or inbox.is_relative_to(library):
        return True
    for inner, outer in ((library, inbox), (inbox, library)):
        for candidate in (inner, *inner.parents):
            try:
                if candidate.samefile(outer):
                    return True
            except (FileNotFoundError, NotADirectoryError):
                # The final folder need not exist for an ancestor to be an alias.
                continue
    return False


def allowed_local_roots(hass: HomeAssistant) -> tuple[Path, ...]:
    """Return the canonical roots from which artwork may be read or deleted."""
    roots = {
        _canonical(hass.config.path()),
        _canonical("/media"),
    }

    media_dirs = getattr(hass.config, "media_dirs", {}) or {}
    roots.update(_canonical(path) for path in media_dirs.values())
    return tuple(roots)


def ensure_allowed_local_path(
    hass: HomeAssistant,
    path: str | os.PathLike[str],
) -> Path:
    """Resolve a path and reject traversal, prefix collisions, and symlink escapes."""
    candidate = _canonical(path)
    if not any(candidate.is_relative_to(root) for root in allowed_local_roots(hass)):
        raise UnsafeLocalPathError("Artwork path is outside the allowed local directories")
    return candidate


def open_regular_local_file(path: Path, *, dir_fd: int | None = None) -> BinaryIO:
    """Open a trusted path without following a replaced leaf or blocking on a FIFO."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise UnsafeLocalPathError("Expected a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def read_limited_bytes(handle: BinaryIO, max_bytes: int) -> bytes:
    """Reject an oversized file before reading and bound reads if it grows."""
    if os.fstat(handle.fileno()).st_size > max_bytes:
        raise LocalFileTooLargeError
    data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise LocalFileTooLargeError
    return data


def same_file_version(first: os.stat_result, second: os.stat_result, *, ignore_ctime: bool = False) -> bool:
    """Compare identity and content metadata without comparing access time."""
    return (
        os.path.samestat(first, second)
        and first.st_size == second.st_size
        and first.st_mtime_ns == second.st_mtime_ns
        and (ignore_ctime or first.st_ctime_ns == second.st_ctime_ns)
    )


def same_file_identity_and_attributes(first: os.stat_result, second: os.stat_result) -> bool:
    """Compare identity and non-time attributes before a fresh content check."""
    return (
        os.path.samestat(first, second)
        and (first.st_size, first.st_mode, first.st_nlink, first.st_uid, first.st_gid)
        == (second.st_size, second.st_mode, second.st_nlink, second.st_uid, second.st_gid)
    )


def is_single_link_regular_file(info: os.stat_result) -> bool:
    """An enrolled image must not have another hard link."""
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def has_exact_entry_name(path: Path) -> bool:
    """Use the stored spelling even if filesystem lookup folds case."""
    with os.scandir(path.parent) as entries:
        return any(entry.name == path.name for entry in entries)


def _pillow_opens_avif() -> bool:
    """True when this Pillow has its AVIF codec (bundled since Pillow 11.3)."""
    try:
        from PIL import features

        return bool(features.check_module("avif"))
    except Exception:  # noqa: BLE001 - ValueError: an older Pillow without the module
        return False


# 2.1.2: the image formats the library accepts, shared by the share API, the
# curator's inbox and library scans and the library checks. Each one works end
# to end: AI tagging (sent as JPEG when a provider cannot read the format),
# the JPEG thumbnail, the TV preview, the TV upload (always JPEG), and the
# card and Media panel, which show the original in the browser. TIFF is left
# out: Pillow opens it, but most browsers cannot show it. HEIC needs
# pillow-heif.
_SUFFIX_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".mpo": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}
_SUFFIX_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".mpo": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
    ".gif": "GIF",
    ".bmp": "BMP",
}
if _pillow_opens_avif():
    _SUFFIX_CONTENT_TYPES[".avif"] = "image/avif"
    _SUFFIX_FORMATS[".avif"] = "AVIF"

LIBRARY_IMAGE_SUFFIXES = frozenset(_SUFFIX_CONTENT_TYPES)
# The Pillow decoders allowed for library images (no other plugin is tried).
LIBRARY_PILLOW_FORMATS = tuple(sorted(set(_SUFFIX_FORMATS.values())))


def is_library_image(name: str | os.PathLike[str]) -> bool:
    """Whether a file name has a library image suffix (case-insensitive)."""
    return Path(name).suffix.lower() in LIBRARY_IMAGE_SUFFIXES


def is_enrolled_image_name(name: object) -> bool:
    """A name that can be registered in an enrolled Primary."""
    return isinstance(name, str) and not any(char in name for char in ("/", "\\", "\0")) and is_library_image(name)


def library_unreadable_reason(
    hass: HomeAssistant, library_dir: str | os.PathLike[str]
) -> str | None:
    """Blocking: return why the library directory cannot be trusted, or None.

    Deletions propagate to every box, so a missing mount must never look
    like a library whose files were all removed; long jobs over the library
    use the same check before touching any file.
    """
    try:
        trusted = ensure_allowed_local_path(hass, library_dir)
    except UnsafeLocalPathError as err:
        return str(err)
    if not trusted.exists():
        return "the folder does not exist"
    if not trusted.is_dir():
        return "the path is not a folder"
    try:
        with os.scandir(trusted) as entries:
            has_image = any(is_library_image(entry.name) for entry in entries)
    except OSError as err:
        return f"the folder cannot be read: {err.strerror or err}"
    if not has_image:
        return NO_IMAGES_REASON
    return None


def bare_name_root(hass: HomeAssistant) -> tuple[Path, bool]:
    """Where a bare upload name (or a relative path) is looked up (2.1.5).

    Returns (folder, is_client_cache). A primary uses its library entry's
    ``library_dir``. A client has no library folder; it serves library files
    from its frame cache under their library names, so a bare name is looked
    up there. Before the library loads, the library entry's options decide.
    2.1.4 always used the hard-coded /media/frame/library.
    """
    from .cache import CACHE_DIR
    from .const import CONF_LIBRARY_DIR, CONF_ROLE, DEFAULT_LIBRARY_DIR, ROLE_CLIENT
    from .roles import library_entry, library_runtime

    def _path(value) -> Path | None:
        return Path(value) if isinstance(value, str | os.PathLike) and str(value) else None

    runtime = library_runtime(hass)
    if runtime is not None:
        if getattr(runtime, "role", None) == ROLE_CLIENT:
            cache = _path(getattr(getattr(runtime, "cache", None), "root", None))
            return (cache or CACHE_DIR), True
        primary = getattr(runtime, "primary", None)
        if (folder := _path(getattr(primary, "library_dir", None))) is not None:
            return folder, False
    entry = library_entry(hass)
    if entry is not None and entry.data.get(CONF_ROLE) == ROLE_CLIENT:
        return CACHE_DIR, True
    options = entry.options if entry is not None else {}
    return Path(options.get(CONF_LIBRARY_DIR) or DEFAULT_LIBRARY_DIR), False


def resolve_upload_source(hass: HomeAssistant, source: str) -> Path:
    """Resolve the documented local upload aliases inside the trusted roots.

    ``/config/...``, ``/media/...`` and absolute paths are used as they are; a
    bare name or a relative path is looked up in :func:`bare_name_root`.
    The result must stay inside the allowed roots (traversal is rejected).
    """
    expanded = os.path.expanduser(source)
    if expanded == "/config":
        candidate = Path(hass.config.path())
    elif expanded.startswith("/config/"):
        candidate = Path(hass.config.path(expanded.removeprefix("/config/")))
    elif expanded == "/media" or expanded.startswith("/media/"):
        candidate = Path(expanded)
    elif Path(expanded).is_absolute():
        candidate = Path(expanded)
    else:
        candidate = bare_name_root(hass)[0] / expanded
    return ensure_allowed_local_path(hass, candidate)


def is_bare_upload_name(source: str) -> bool:
    """Whether ``source`` is looked up in :func:`bare_name_root`."""
    expanded = os.path.expanduser(source)
    return not (
        expanded == "/config"
        or expanded.startswith(("/config/", "/media/"))
        or expanded == "/media"
        or Path(expanded).is_absolute()
    )


def media_identifier(path: str | os.PathLike[str]) -> str:
    """Create a stable opaque identifier without exposing the filesystem path."""
    normalized = os.path.normcase(str(_canonical(path))).encode("utf-8")
    return f"local-{hashlib.sha256(normalized).hexdigest()}"


def is_local_media_identifier(value: str) -> bool:
    """Return whether a string has the exact opaque local-art ID format."""
    prefix = "local-"
    digest = value.removeprefix(prefix)
    return (
        value.startswith(prefix)
        and len(digest) == hashlib.sha256().digest_size * 2
        and all(character in "0123456789abcdef" for character in digest)
    )


def image_content_type(path: str | os.PathLike[str]) -> str:
    """Return an image response type derived from the trusted file extension.

    A library suffix maps to its type explicitly (``mimetypes`` differs between
    Python versions); anything else is ``application/octet-stream``.
    """
    return _SUFFIX_CONTENT_TYPES.get(
        Path(path).suffix.lower(), "application/octet-stream"
    )
