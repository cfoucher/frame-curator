"""Strict, bounded reads of local image tag files."""

import errno
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from homeassistant.core import HomeAssistant

from .ai import _unique_keys, normalize_analysis_tags
from .file_access import ensure_allowed_local_path, open_regular_local_file, same_file_version

MAX_TAG_FILE_BYTES = 64 * 1024
MAX_TAG_FILE_ENTRIES = 50


class InvalidTagFile(ValueError):
    """The sidecar exists but cannot supply specified tags."""


@dataclass(frozen=True, slots=True)
class TagFile:
    """The parsed tags, original bytes and identity of one valid sidecar."""

    tags: list[str]
    data: bytes
    version: os.stat_result


def tag_file_path(image: Path) -> Path:
    """Return the exact, adjacent tag file name for this image."""
    return image.with_name(f"{image.name}.tags.json")


def read_tag_file(hass: HomeAssistant, image: Path) -> list[str] | None:
    """Blocking: return normalized specified tags, None if absent, or raise."""
    tag_file = read_tag_file_snapshot(hass, image)
    return tag_file.tags if tag_file is not None else None


def read_tag_file_snapshot(hass: HomeAssistant, image: Path) -> TagFile | None:
    """Blocking: read a sidecar and retain the identity needed to consume it."""
    try:
        parent = ensure_allowed_local_path(hass, image.parent)
        path = tag_file_path(parent / image.name)
        try:
            version = path.lstat()
        except OSError as err:
            if err.errno in {errno.ENOENT, errno.ENAMETOOLONG}:
                return None
            raise
        if not stat.S_ISREG(version.st_mode) or version.st_size > MAX_TAG_FILE_BYTES:
            raise InvalidTagFile("Expected a regular file of at most 64 KiB")
        with open_regular_local_file(path) as handle:
            if not same_file_version(version, os.fstat(handle.fileno())):
                raise InvalidTagFile("File changed before it could be read")
            data = handle.read(MAX_TAG_FILE_BYTES + 1)
            if len(data) > MAX_TAG_FILE_BYTES:
                raise InvalidTagFile("File exceeds 64 KiB")
            if ensure_allowed_local_path(hass, path) != path or not same_file_version(version, path.lstat()):
                raise InvalidTagFile("File changed while it was read")
        parsed = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys)
        if not isinstance(parsed, dict) or set(parsed) != {"tags"}:
            raise InvalidTagFile("Expected an object with a single 'tags' field")
        raw_tags = parsed["tags"]
        if not isinstance(raw_tags, list) or len(raw_tags) > MAX_TAG_FILE_ENTRIES:
            raise InvalidTagFile("Expected a list of at most 50 tags")
        tags = normalize_analysis_tags(raw_tags)
        for tag in tags:
            tag.encode("utf-8")  # JSON escapes can produce lone surrogates.
    except InvalidTagFile:
        raise
    except (OSError, RuntimeError, ValueError) as err:
        # Do not log the JSON or disclose a symlink target.
        raise InvalidTagFile("Unable to read a valid UTF-8 tag file") from err
    return TagFile(tags, data, version)
