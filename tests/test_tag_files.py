"""Tests for the local tag file contract."""

import json
import os
from contextlib import contextmanager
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


def model_cold_tag_open(monkeypatch, tag_path, *, shift_mtime=False, on_open=None):
    from custom_components.frame_curator import tag_files

    lstat, open_file = Path.lstat, tag_files.open_regular_local_file
    opened = []

    def cold_lstat(path):
        actual = lstat(path)
        if path != tag_path or opened:
            return actual
        return os.stat_result(tuple(actual), {
            "st_atime_ns": actual.st_atime_ns,
            "st_mtime_ns": actual.st_mtime_ns + int(shift_mtime),
            "st_ctime_ns": actual.st_ctime_ns + 1,
        })

    def settle_on_open(path):
        if path == tag_path:
            opened.append(path)
            if on_open is not None:
                on_open(len(opened))
        return open_file(path)

    monkeypatch.setattr(Path, "lstat", cold_lstat)
    monkeypatch.setattr(tag_files, "open_regular_local_file", settle_on_open)
    return opened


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


@pytest.mark.parametrize("shift_mtime", [False, True], ids=["ctime", "mtime-and-ctime"])
def test_cold_tag_metadata_restarts_admission_once(hass, pair, monkeypatch, shift_mtime):
    from custom_components.frame_curator.tag_files import read_tag_file_snapshot

    image, tags = pair
    payload = b'{"tags":["nature"]}'
    tags.write_bytes(payload)
    opened = model_cold_tag_open(monkeypatch, tags, shift_mtime=shift_mtime)
    result = read_tag_file_snapshot(hass, image)
    assert opened == [tags, tags]
    assert result.data == payload and result.tags == ["nature"]
    assert result.version.st_mtime_ns == tags.lstat().st_mtime_ns
    assert result.version.st_ctime_ns == tags.lstat().st_ctime_ns


@pytest.mark.parametrize("change", ["replacement-first", "replacement-second", "in-place-second"])
def test_cold_tag_retry_does_not_accept_later_changes(hass, pair, monkeypatch, change):
    from custom_components.frame_curator.tag_files import TagFileChangedError, read_tag_file_snapshot

    image, tags = pair
    payload = b'{"tags":["nature"]}'
    replacement_bytes = b'{"tags":["winter"]}'
    tags.write_bytes(payload)
    before = tags.lstat()
    alternate = tags.with_suffix(".new")
    alternate.write_bytes(replacement_bytes)
    os.utime(alternate, ns=(before.st_atime_ns, before.st_mtime_ns))

    def mutate_on_open(attempt):
        if change == "replacement-first" and attempt == 1 or change == "replacement-second" and attempt == 2:
            alternate.replace(tags)
        elif change == "in-place-second" and attempt == 2:
            tags.write_bytes(replacement_bytes)
            os.utime(tags, ns=(before.st_atime_ns, before.st_mtime_ns))

    opened = model_cold_tag_open(monkeypatch, tags, on_open=mutate_on_open)
    with pytest.raises(TagFileChangedError, match="changed"):
        read_tag_file_snapshot(hass, image)
    assert tags.read_bytes() == replacement_bytes
    assert len(opened) == (1 if change == "replacement-first" else 2)


def test_tag_metadata_change_after_read_does_not_start_a_new_admission(hass, pair, monkeypatch):
    from custom_components.frame_curator import tag_files

    image, tags = pair
    payload = b'{"tags":["nature"]}'
    tags.write_bytes(payload)
    open_file = tag_files.open_regular_local_file
    opened = []

    @contextmanager
    def change_on_close(path):
        opened.append(path)
        with open_file(path) as handle:
            yield handle
        before = path.lstat()
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000))

    monkeypatch.setattr(tag_files, "open_regular_local_file", change_on_close)
    with pytest.raises(tag_files.TagFileChangedError, match="changed"):
        tag_files.read_tag_file_snapshot(hass, image)
    assert opened == [tags]
    assert tags.read_bytes() == payload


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
