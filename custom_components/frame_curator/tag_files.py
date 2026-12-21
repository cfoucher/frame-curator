"""Strict, bounded reads of local image tag files."""

import errno
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from homeassistant.core import HomeAssistant

from .ai import _unique_keys, normalize_analysis_tags
from .file_access import (
    UnsafeLocalPathError,
    ensure_allowed_local_path,
    has_exact_entry_name,
    open_regular_local_file,
    same_file_identity_and_attributes,
    same_file_version,
)

MAX_TAG_FILE_BYTES = 64 * 1024
MAX_TAG_FILE_ENTRIES = 50


class InvalidTagFile(ValueError):
    """The sidecar exists but cannot supply specified tags."""


class TagFileChangedError(OSError):
    """The sidecar changed during a read. Leave the pair for another attempt."""


@dataclass(frozen=True, slots=True)
class TagFile:
    """The parsed tags, original bytes and identity of one valid sidecar."""

    tags: list[str]
    data: bytes
    version: os.stat_result
    # The first pathname snapshot when admission restarted before reading.
    initial_version: os.stat_result | None = None


def tag_file_path(image: Path) -> Path:
    """Return the exact, adjacent tag file name for this image."""
    return image.with_name(f"{image.name}.tags.json")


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
        if not has_exact_entry_name(path):
            # A stable case-folded lookup is absent by our naming rules. An
            # entry that vanished or changed after lstat is a retry instead.
            _check_version(hass, path, version, exact_name=False)
            return None
        if not stat.S_ISREG(version.st_mode) or version.st_size > MAX_TAG_FILE_BYTES:
            raise InvalidTagFile("Expected a regular file of at most 64 KiB")
        initial_version = version
        try:
            for attempt in range(2):
                with open_regular_local_file(path) as handle:
                    fd = handle.fileno()
                    opened = os.fstat(fd)
                    if same_file_version(version, opened):
                        data = handle.read(MAX_TAG_FILE_BYTES + 1)
                        if len(data) != version.st_size or not same_file_version(version, os.fstat(fd)):
                            raise TagFileChangedError("Tag file changed while it was read")
                        break
                if attempt or not same_file_identity_and_attributes(version, opened):
                    raise TagFileChangedError("Tag file changed before it could be read")
                # An open can settle a cold pathname snapshot. Trust nothing
                # from that attempt until a fresh path and descriptor agree.
                _check_version(hass, path, opened)
                version = opened
        except TagFileChangedError:
            raise
        except (OSError, UnsafeLocalPathError):
            _check_version(hass, path, version)
            raise
        _check_version(hass, path, version)
        if len(data) > MAX_TAG_FILE_BYTES:
            raise InvalidTagFile("File exceeds 64 KiB")
        parsed = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys)
        if not isinstance(parsed, dict) or set(parsed) != {"tags"}:
            raise InvalidTagFile("Expected an object with a single 'tags' field")
        raw_tags = parsed["tags"]
        if not isinstance(raw_tags, list) or len(raw_tags) > MAX_TAG_FILE_ENTRIES:
            raise InvalidTagFile("Expected a list of at most 50 tags")
        tags = normalize_analysis_tags(raw_tags)
    except (InvalidTagFile, TagFileChangedError):
        raise
    except (OSError, RuntimeError, ValueError) as err:
        # Do not log the JSON or disclose a symlink target.
        raise InvalidTagFile("Unable to read a valid UTF-8 tag file") from err
    return TagFile(tags, data, version, initial_version if initial_version is not version else None)


def _check_version(hass: HomeAssistant, path: Path, version: os.stat_result, *, exact_name: bool = True) -> None:
    try:
        if same_file_version(version, path.lstat()):
            if not exact_name or (ensure_allowed_local_path(hass, path) == path and has_exact_entry_name(path)):
                return
    except (FileNotFoundError, UnsafeLocalPathError):
        pass
    raise TagFileChangedError("Tag file changed while it was read")
