"""Test upstream sync state and commit ranges."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT_PATH = Path(__file__).resolve().parents[1] / ".github" / "upstream-sync" / "check_upstream.py"
PATH_CHECK_SCRIPT = SCRIPT_PATH.with_name("check_pr_paths.py")
PATH_CHECK_WORKFLOW = SCRIPT_PATH.parents[1] / "workflows" / "upstream-sync-paths.yml"
spec = importlib.util.spec_from_file_location("check_upstream", SCRIPT_PATH)
check_upstream = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_upstream)

CLI_ARGS = ["--repo", "cfoucher/frame-curator", "--upstream-url", "https://example.com/upstream.git"]
SYNC_HEADING = "## Upstream sync result"


def _comment(body, *, login="cfoucher", author_type="User", assoc="OWNER"):
    return {"body": body, "login": login, "type": author_type, "assoc": assoc}


def _bot_comment(body):
    return _comment(body, login="pullfrog[bot]", author_type="Bot", assoc="NONE")


def _marker(sha):
    return f"<!-- upstream-sync last={sha} -->"


def test_find_last_marker_newest_comment_wins():
    comments = [
        _comment(_marker("a" * 40)),
        _comment("no marker"),
        _comment(f"x {_marker('b' * 40)} y"),
    ]
    assert check_upstream.find_last_marker(comments) == "b" * 40


def test_find_last_marker_last_marker_within_body():
    body = f"{_marker('a' * 40)}\n<!-- upstream-sync\nlast={'c' * 40} -->"
    assert check_upstream.find_last_marker([_comment(body)]) == "c" * 40


def test_find_last_marker_none_raises():
    with pytest.raises(check_upstream.SyncStateError):
        check_upstream.find_last_marker([
            _comment("<!-- upstream-sync last=xyz -->"),
            _comment(_marker("a" * 40), login="contributor", assoc="CONTRIBUTOR"),
        ])


def test_find_last_marker_ignores_owner_quote():
    comments = [_comment(_marker("a" * 40)), _comment(f"Earlier result:\n \t> {_marker('b' * 40)}")]
    assert check_upstream.find_last_marker(comments) == "a" * 40


@pytest.mark.parametrize("fence,other_fence", [("`", "~"), ("~", "`")])
def test_find_last_marker_ignores_fenced_markers(fence, other_fence):
    body = "\n".join([
        fence * 4 + "markdown",
        fence * 3,
        other_fence * 4,
        _marker("b" * 40),
        fence * 5,
        _marker("c" * 40),
        fence * 3,
        _marker("d" * 40),
    ])
    assert check_upstream.find_last_marker([_comment(body)]) == "c" * 40


def test_find_last_marker_ignores_untrusted_user():
    comments = [
        _comment(_marker("a" * 40)),
        _comment(f"{SYNC_HEADING}\n{_marker('b' * 40)}", login="contributor", assoc="CONTRIBUTOR"),
    ]
    assert check_upstream.find_last_marker(comments) == "a" * 40


@pytest.mark.parametrize("body", ["Enrichment reply", f"> {SYNC_HEADING}", f"```\n{SYNC_HEADING}\n```"])
def test_find_last_marker_ignores_bot_comment_without_sync_heading(body):
    comments = [_comment(_marker("a" * 40)), _bot_comment(f"{body}\n{_marker('b' * 40)}")]
    assert check_upstream.find_last_marker(comments) == "a" * 40


def test_find_last_marker_accepts_bot_result_with_footer():
    result = _bot_comment(
        f"{SYNC_HEADING}\n\n{_marker('b' * 40)}\n\n<!-- PULLFROG_DIVIDER_DO_NOT_REMOVE_PLZ -->\nPullfrog footer"
    )
    assert check_upstream.find_last_marker([_comment(_marker("a" * 40)), result]) == "b" * 40


@pytest.mark.parametrize("assoc", ["OWNER", "MEMBER", "COLLABORATOR"])
def test_find_last_marker_accepts_newer_maintainer_reset(assoc):
    comments = [
        _bot_comment(f"{SYNC_HEADING}\n{_marker('b' * 40)}"),
        _comment(_marker("a" * 40), assoc=assoc),
    ]
    assert check_upstream.find_last_marker(comments) == "a" * 40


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


def test_path_workflow_uses_pr_author_and_trusted_checkout():
    workflow = yaml.load(PATH_CHECK_WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"pull_request_target"}
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["paths"]
    assert job["if"].strip() == (
        "startsWith(github.head_ref, 'upstream-sync/') || "
        "github.event.pull_request.user.login == 'pullfrog[bot]'"
    )
    (checkout,) = [step for step in job["steps"] if "uses" in step]
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert checkout["with"]["persist-credentials"] == "false"


@pytest.mark.parametrize(("base", "expected"), [("custom-default", 0), ("other", 1)])
def test_path_workflow_checks_base_before_checkout(base, expected):
    workflow = yaml.load(PATH_CHECK_WORKFLOW.read_text(), Loader=yaml.BaseLoader)
    guard = workflow["jobs"]["paths"]["steps"][0]
    assert guard["env"] == {
        "BASE_REF": "${{ github.event.pull_request.base.ref }}",
        "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
    }
    result = subprocess.run(
        ["bash", "-e", "-c", guard["run"]],
        env={"BASE_REF": base, "DEFAULT_BRANCH": "custom-default"},
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == expected, result.stderr


@pytest.mark.parametrize(("path", "before", "after", "allowed"), [
    (".github/workflows/test.yml", "original", "changed", False),
    ("tools/verify.py", "original", None, False),
    (".github", None, "replacement", False),
    ("tools", None, "replacement", False),
    ("pyproject.toml", None, "new", False),
    ("requirements_test.txt", None, "new", False),
    ("nested/Requirements-Test.txt", None, "new", False),
    ("conftest.py", None, "new", False),
    ("tests/conftest.py", "original", "changed", False),
    ("tests/imports/conftest.py", None, "new", False),
    ("setup.py", None, "new", False),
    ("setup.cfg", None, "new", False),
    ("tox.ini", None, "new", False),
    ("constraints-min.txt", None, "new", False),
    ("frontend/package.json", None, "new", False),
    (".gitmodules", None, "new", False),
    ("frontend/uv.lock", None, "new", False),
    ("frontend/pnpm-lock.yaml", None, "new", False),
    ("custom_components/frame_curator/manifest.json",
     '{"requirements": ["a==1"]}', '{"requirements": ["a==2"]}', False),
    ("custom_components/frame_curator/manifest.json",
     '{"requirements": ["a==1"]}', None, False),
    ("custom_components/frame_curator/manifest.json",
     '{"requirements": ["a==1"]}', '{broken', False),
    ("custom_components/frame_curator/manifest.json",
     '{"requirements": ["a==1"]}', '{"requirements": ["a==1"], "integration_type": "hub"}', True),
    ("tests/test_new.py", None, "new", True),
    ("docs/constraints.md", None, "new", True),
    ("example/conftest.py", None, "new", True),
])
def test_path_check_applies_to_pr_changes(git_dir, path, before, after, allowed):
    file = git_dir / path
    file.parent.mkdir(parents=True, exist_ok=True)
    if before is not None:
        file.write_text(before)
        _git(git_dir, "add", "--", path)
    ancestor = _commit(git_dir, "common ancestor")
    # A dependency change on the base branch alone is outside the PR diff.
    (git_dir / "base.lock").write_text("updated on main")
    _git(git_dir, "add", "base.lock")
    base = _commit(git_dir, "advance main")
    _git(git_dir, "switch", "-c", "upstream-sync/sample", ancestor)
    if after is None:
        file.unlink()
    else:
        file.write_text(after)
    _git(git_dir, "add", "-A")
    head = _commit(git_dir, "upstream port")

    result = subprocess.run(
        [sys.executable, str(PATH_CHECK_SCRIPT), base, head],
        cwd=git_dir, capture_output=True, text=True, check=False,
    )

    if allowed:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode == 1, result.stderr
        assert path in result.stderr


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

    with pytest.raises(check_upstream.SyncStateError, match="is not an ancestor"):
        check_upstream.count_new_commits(git_dir, last, head)


def test_count_new_commits_reports_missing_object_as_command_failure(git_dir):
    head = _commit(git_dir, "head")
    with pytest.raises(check_upstream.SyncStateError, match=r"git merge-base --is-ancestor.*failed.*fatal:") as error:
        check_upstream.count_new_commits(git_dir, "a" * 40, head)
    assert "is not an ancestor" not in str(error.value)


@pytest.mark.parametrize("append_untrusted_quote", [False, True], ids=["newest-wins", "ignore-later-quote"])
def test_main_reads_trusted_marker_beyond_first_page(monkeypatch, tmp_path, append_untrusted_quote):
    comments = [_comment("no marker")] * 30
    comments.append(_bot_comment(f"{SYNC_HEADING}\n{_marker('b' * 40)}"))
    if append_untrusted_quote:
        comments.append(_comment(f"> {_marker('d' * 40)}", login="outsider", assoc="NONE"))
    api_calls = []
    jq_filter = ".[] | {body, login: .user.login, type: .user.type, assoc: .author_association} | tojson"
    head = "e" * 40

    def fake_run(*args, cwd=None):
        if args[:3] == ("gh", "issue", "list"):
            return '[{"number": 23}]'
        if args[:3] == ("gh", "issue", "view"):
            return json.dumps({"body": _marker("a" * 40)})
        if args[:2] == ("gh", "api"):
            api_calls.append(args)
            page = comments if "--paginate" in args else comments[:30]
            records = page if args[-1] == jq_filter else [comment["body"] for comment in page]
            return "\n".join(json.dumps(record) for record in records)
        if args[:2] == ("git", "fetch"):
            return ""
        if args == ("git", "rev-parse", "FETCH_HEAD"):
            return f"{head}\n"
        if args[:3] == ("git", "merge-base", "--is-ancestor"):
            return ""
        if args[:3] == ("git", "rev-list", "--count"):
            return "2\n"
        pytest.fail(f"Unexpected command: {args}")

    monkeypatch.setattr(check_upstream, "_run", fake_run)
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert check_upstream.main(CLI_ARGS) == 0
    assert output.read_text() == f"issue=23\nlast={'b' * 40}\nhead={head}\ncount=2\n"
    assert api_calls == [("gh", "api", "--paginate", "repos/cfoucher/frame-curator/issues/23/comments", "--jq", jq_filter)]


def test_main_reports_command_error_without_token(monkeypatch, capsys):
    monkeypatch.setenv("GH_TOKEN", "sensitive-token")

    def fail_run(*args, cwd=None):
        raise subprocess.CalledProcessError(
            1, args, output="private stdout", stderr="gh: connection failed\nsensitive-token\n" + "x" * 500
        )

    monkeypatch.setattr(check_upstream, "_run", fail_run)

    assert check_upstream.main(CLI_ARGS) == 1
    error = capsys.readouterr().out
    assert error.startswith("::error::gh issue list")
    assert "gh: connection failed" in error
    assert "sensitive-token" not in error
    assert "private stdout" not in error
    assert "x" * 500 not in error
    assert len(error.splitlines()) == 1
