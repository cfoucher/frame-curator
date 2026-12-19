"""Find the upstream commits after the last recorded sync."""

import argparse
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

MARKER_RE = re.compile(r"<!--\s*upstream-sync\s+last=([0-9a-f]{40})\s*-->")
FENCE_RE = re.compile(r"[ \t]*(`{3,}|~{3,})(.*)")
MAINTAINER_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
SYNC_HEADING = "## Upstream sync result"


class SyncStateError(Exception):
    """The recorded upstream sync state cannot determine a commit range."""


def _unquoted_text(body: str) -> str:
    """Exclude block quotes and fenced code without joining marker fragments."""
    lines = []
    fence = ""
    for line in body.splitlines():
        if line.lstrip().startswith(">"):
            lines.append(">")
            continue

        match = FENCE_RE.fullmatch(line)
        if fence:
            if match:
                delimiter, suffix = match.groups()
                if delimiter.startswith(fence) and not suffix.strip():
                    fence = ""
            lines.append(">")
            continue

        if match:
            delimiter, suffix = match.groups()
            if delimiter.startswith("~") or "`" not in suffix:
                fence = delimiter
                lines.append(">")
                continue
        lines.append(line)
    return "\n".join(lines)


def find_last_marker(comments: list[dict]) -> str:
    """Return the last valid marker from the newest trusted comment."""
    for comment in reversed(comments):
        text = _unquoted_text(comment["body"] or "")
        is_sync_result = (
            comment.get("type") == "Bot"
            and comment.get("login") == "pullfrog[bot]"
            and SYNC_HEADING in text.split("\n")
        )
        if comment["assoc"] not in MAINTAINER_ASSOCIATIONS and not is_sync_result:
            continue
        markers = MARKER_RE.findall(text)
        if markers:
            return markers[-1]
    raise SyncStateError("No trusted upstream sync marker found in the issue or its comments")


def pick_issue(issues: list[dict]) -> int:
    """Return the number of the sole matching issue."""
    if len(issues) != 1:
        raise SyncStateError(f"Expected exactly one open upstream sync issue, found {len(issues)}")
    return issues[0]["number"]


def _run(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


def _command_failure(exc: subprocess.CalledProcessError) -> str:
    command = shlex.join(exc.cmd)
    stderr = exc.stderr or ""
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        if token := os.environ.get(name):
            command = command.replace(token, "[redacted]")
            stderr = stderr.replace(token, "[redacted]")
    excerpt = " ".join(stderr.split())[:300]
    message = f"{command} failed (exit {exc.returncode})"
    return f"{message}: {excerpt}" if excerpt else message


def count_new_commits(git_dir: Path, last: str, head: str) -> int:
    """Count commits after last, which must be an ancestor of head."""
    try:
        _run("git", "merge-base", "--is-ancestor", last, head, cwd=git_dir)
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 1:
            raise SyncStateError(f"Recorded upstream commit {last} is not an ancestor of {head}") from exc
        raise SyncStateError(_command_failure(exc)) from exc
    return int(_run("git", "rev-list", "--count", f"{last}..{head}", cwd=git_dir))


def main(argv: list[str] | None = None) -> int:
    """Read the sync state, fetch upstream, and write the commit range."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--upstream-url", required=True)
    parser.add_argument("--upstream-branch", default="main")
    parser.add_argument("--label", default="upstream-sync")
    args = parser.parse_args(argv)

    try:
        issues = json.loads(_run("gh", "issue", "list", "--repo", args.repo, "--label", args.label, "--json", "number"))
        issue = pick_issue(issues)
        issue_body = json.loads(_run("gh", "issue", "view", str(issue), "--repo", args.repo, "--json", "body"))["body"]
        comments_json = _run(
            "gh", "api", "--paginate", f"repos/{args.repo}/issues/{issue}/comments", "--jq",
            ".[] | {body, login: .user.login, type: .user.type, assoc: .author_association} | tojson",
        )
        comments = [{"body": issue_body, "assoc": "OWNER"}]
        comments.extend(json.loads(line) for line in comments_json.split("\n") if line.strip())
        last = find_last_marker(comments)

        git_dir = Path.cwd()
        _run("git", "fetch", "--no-tags", args.upstream_url, args.upstream_branch, cwd=git_dir)
        head = _run("git", "rev-parse", "FETCH_HEAD", cwd=git_dir).strip()
        count = count_new_commits(git_dir, last, head)
    except SyncStateError as exc:
        print(f"::error::{exc}")
        return 1
    except subprocess.CalledProcessError as exc:
        print(f"::error::{_command_failure(exc)}")
        return 1

    output = f"issue={issue}\nlast={last}\nhead={head}\ncount={count}\n"
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as output_file:
            output_file.write(output)
    else:
        print(output, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
