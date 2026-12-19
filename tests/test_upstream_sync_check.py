"""Test the upstream sync check with local Git history."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / ".github" / "upstream-sync" / "check_upstream.py"
spec = importlib.util.spec_from_file_location("check_upstream", SCRIPT_PATH)
check_upstream = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_upstream)


def test_find_last_marker_newest_body_wins():
    bodies = [
        "<!-- upstream-sync last=" + "a" * 40 + " -->",
        "no marker",
        "x <!-- upstream-sync last=" + "b" * 40 + " --> y",
    ]
    assert check_upstream.find_last_marker(bodies) == "b" * 40


def test_find_last_marker_last_marker_within_body():
    body = f"<!-- upstream-sync last={'a' * 40} -->\n<!-- upstream-sync last={'c' * 40} -->"
    assert check_upstream.find_last_marker([body]) == "c" * 40


def test_find_last_marker_none_raises():
    with pytest.raises(check_upstream.SyncStateError):
        check_upstream.find_last_marker(["hello", "<!-- upstream-sync last=xyz -->"])


def test_pick_issue_exactly_one():
    assert check_upstream.pick_issue([{"number": 7}]) == 7


@pytest.mark.parametrize("issues", [[], [{"number": 1}, {"number": 2}]])
def test_pick_issue_zero_or_many_raises(issues):
    with pytest.raises(check_upstream.SyncStateError, match=rf"\b{len(issues)}\b"):
        check_upstream.pick_issue(issues)


def _git(git_dir, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=git_dir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def git_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "unused-gitconfig"))
    _git(tmp_path, "init", "--initial-branch=main")
    return tmp_path


def _commit(git_dir, message):
    _git(git_dir, "commit", "--allow-empty", "-m", message)
    return _git(git_dir, "rev-parse", "HEAD")


def test_count_new_commits(git_dir):
    first = _commit(git_dir, "first")
    _commit(git_dir, "second")
    third = _commit(git_dir, "third")

    assert check_upstream.count_new_commits(git_dir, first, third) == 2
    assert check_upstream.count_new_commits(git_dir, third, third) == 0


def test_count_new_commits_not_ancestor_raises(git_dir):
    root = _commit(git_dir, "root")
    last = _commit(git_dir, "last")
    _git(git_dir, "switch", "-c", "sibling", root)
    head = _commit(git_dir, "head")

    with pytest.raises(check_upstream.SyncStateError):
        check_upstream.count_new_commits(git_dir, last, head)
