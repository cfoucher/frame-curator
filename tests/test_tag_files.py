"""Tests for the local tag file contract."""

import json
import os
from pathlib import Path

import pytest


def mock_case_insensitive_lookup(monkeypatch, requested, actual):
    """Model case-folding lookup while the directory retains the real spelling."""
    lstat, stat, path_lstat, open_file, unlink = os.lstat, os.stat, Path.lstat, os.open, os.unlink

    def lookup(path):
        if os.fspath(path) == str(requested):
            try:
                lstat(requested)
            except FileNotFoundError:
                return actual
        return path

    monkeypatch.setattr(os, "lstat", lambda path, *args, **kw: lstat(lookup(path), *args, **kw))
    monkeypatch.setattr(os, "stat", lambda path, *args, **kw: stat(lookup(path), *args, **kw))
    monkeypatch.setattr(Path, "lstat", lambda path: path_lstat(Path(lookup(path))))
    monkeypatch.setattr(os, "open", lambda path, *args, **kw: open_file(lookup(path), *args, **kw))
    monkeypatch.setattr(os, "unlink", lambda path, *args, **kw: unlink(lookup(path), *args, **kw))


@pytest.fixture
def pair(hass, tmp_path):
    root = tmp_path / "config"
    root.mkdir()
    hass.config.config_dir = str(root)
    return root / "art.png", root / "art.png.tags.json"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, None),
        (b'{"tags":[]}', []),
        (b'{"tags":["  Green \\t HILL ", "green hill", "SNOW"]}', ["green hill", "snow"]),
        (json.dumps({"tags": [str(i) for i in range(50)]}).encode(), [str(i) for i in range(50)]),
        (json.dumps({"tags": ["é" * 80]}).encode(), ["é" * 80]),
        (b'{"tags":[]}'.ljust(65536), []),
    ],
    ids=["absent", "empty", "normalize", "50-entries", "80-characters", "65536-bytes"],
)
def test_reads_exact_tag_file(hass, pair, content, expected):
    from custom_components.frame_curator.tag_files import read_tag_file_snapshot

    image, tags = pair
    tags.with_suffix(".JSON").write_bytes(b'{"tags":["wrong case"]}')
    if content is not None:
        tags.write_bytes(content)
    snapshot = read_tag_file_snapshot(hass, image)
    if expected is None:
        assert snapshot is None
    else:
        assert snapshot.tags == expected
        assert snapshot.data == content
        assert os.path.samestat(snapshot.version, tags.lstat())


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b'["nature"]',
        b'{"tags":"nature"}',
        b'{"tags":[],"extra":false}',
        b'{"tags":[],"tags":[]}',
        b'{"tags":["nature",1]}',
        b'{"tags":["nature","trees, snow"]}',
        b'{"tags":["nature"," \\n\\t "]}',
        b'{"tags":["nature","\\u200b"]}',
        b'{"tags":["\xff"]}',
        b'{"tags":["\\ud800"]}',
        b'{"tags":[]}'.ljust(65537),
        b'{"tags":[' + b"[" * 2000 + b"]" * 2000 + b"]}",
        json.dumps({"tags": ["nature"] * 51}).encode(),
        json.dumps({"tags": ["a" * 81]}).encode(),
    ],
    ids=[
        "empty-file", "array", "tags-not-list", "extra-field", "duplicate-field", "nonstring",
        "comma", "whitespace", "zero-width", "invalid-utf8", "surrogate", "65537-bytes", "deeply-nested",
        "51-entries", "81-characters",
    ],
)
def test_invalid_content_rejects_the_entire_file(hass, pair, content):
    from custom_components.frame_curator.tag_files import InvalidTagFile, read_tag_file_snapshot

    image, tags = pair
    tags.write_bytes(content)
    with pytest.raises(InvalidTagFile):
        read_tag_file_snapshot(hass, image)


@pytest.mark.parametrize("target", ["outside", "inside", "dangling"])
def test_symlink_is_not_a_regular_tag_file(hass, pair, tmp_path, target):
    from custom_components.frame_curator.tag_files import InvalidTagFile, read_tag_file_snapshot

    image, tags = pair
    destination = (tmp_path if target == "outside" else tags.parent) / "target.json"
    if target != "dangling":
        destination.write_bytes(b'{"tags":["nature"]}')
    tags.symlink_to(destination)
    with pytest.raises(InvalidTagFile):
        read_tag_file_snapshot(hass, image)
    assert tags.is_symlink()


def test_tag_file_must_be_inside_allowed_roots(hass, pair, tmp_path):
    from custom_components.frame_curator.tag_files import InvalidTagFile, read_tag_file_snapshot

    (tmp_path / "other.png.tags.json").write_bytes(b'{"tags":[]}')
    with pytest.raises(InvalidTagFile):
        read_tag_file_snapshot(hass, tmp_path / "other.png")


@pytest.mark.parametrize("make_entry", [Path.mkdir, os.mkfifo])
def test_nonregular_entries_are_invalid(hass, pair, make_entry):
    from custom_components.frame_curator.tag_files import InvalidTagFile, read_tag_file_snapshot

    image, tags = pair
    make_entry(tags)
    with pytest.raises(InvalidTagFile):
        read_tag_file_snapshot(hass, image)


def test_unreadable_file_is_invalid(hass, pair, monkeypatch):
    from custom_components.frame_curator.tag_files import InvalidTagFile, read_tag_file_snapshot

    image, tags = pair
    tags.write_bytes(b'{"tags":[]}')
    real_open = os.open

    def deny_file(path, *args, **kwargs):
        if os.fspath(path) in (str(tags), tags.name):
            raise PermissionError("permission denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_file)
    with pytest.raises(InvalidTagFile):
        read_tag_file_snapshot(hass, image)


def test_casefolded_lookup_does_not_accept_wrong_case(hass, pair, monkeypatch):
    from custom_components.frame_curator.tag_files import read_tag_file_snapshot

    image, tags = pair
    wrong_case = tags.with_suffix(".JSON")
    wrong_case.write_bytes(b'{"tags":["nature"]}')
    mock_case_insensitive_lookup(monkeypatch, tags, wrong_case)
    assert read_tag_file_snapshot(hass, image) is None


def test_replacement_during_read_is_retryable(hass, pair, monkeypatch):
    from custom_components.frame_curator import tag_files

    image, tags = pair
    tags.write_bytes(b'{"tags":["nature"]}')
    replacement = tags.with_suffix(".new")
    replacement.write_bytes(b'{"tags":["winter"]}')
    open_file = tag_files.open_regular_local_file

    def open_and_replace(path):
        handle = open_file(path)
        replacement.replace(tags)
        return handle

    monkeypatch.setattr(tag_files, "open_regular_local_file", open_and_replace)
    with pytest.raises(OSError, match="changed"):
        tag_files.read_tag_file_snapshot(hass, image)
    assert tags.read_bytes() == b'{"tags":["winter"]}'


@pytest.mark.parametrize("replace", [False, True], ids=["disappeared", "replaced-with-wrong-case"])
def test_spelling_miss_after_stat_detects_a_change(hass, pair, monkeypatch, replace):
    from custom_components.frame_curator import tag_files

    image, tags = pair
    tags.write_bytes(b'{"tags":["nature"]}')
    scanned = tag_files.has_exact_entry_name

    def change_before_scan(path):
        path.unlink()
        if replace:
            path.with_suffix(".JSON").write_bytes(b'{"tags":["winter"]}')
        return scanned(path)

    monkeypatch.setattr(tag_files, "has_exact_entry_name", change_before_scan)
    with pytest.raises(OSError, match="changed"):
        tag_files.read_tag_file_snapshot(hass, image)
