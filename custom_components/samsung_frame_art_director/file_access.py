"""Trusted local-file helpers for artwork exposed through Home Assistant."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


class UnsafeLocalPathError(ValueError):
    """Raised when a local artwork path leaves the configured trust boundary."""


def _canonical(path: str | os.PathLike[str]) -> Path:
    """Return a normalized path with existing symlinks resolved."""
    return Path(path).expanduser().resolve(strict=False)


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
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}
_SUFFIX_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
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
        return "the folder holds no images"
    return None


def resolve_upload_source(hass: HomeAssistant, source: str) -> Path:
    """Resolve the documented local upload aliases inside the trusted roots."""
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
        candidate = Path("/media/frame/library") / expanded
    return ensure_allowed_local_path(hass, candidate)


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
