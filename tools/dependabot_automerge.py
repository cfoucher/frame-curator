"""Decide if a Dependabot Actions PR qualifies for auto-merge. Fail closed."""

import json
import re
import sys

_GROUP_UPDATE = re.compile(r"Updates `([^`]+)` from (\S+) to (\S+)")
_SINGLE_UPDATE = re.compile(r"Bumps \[([^\]]+)\]\([^)]+\) from (\S+) to (\S+)\.")
_DEPENDENCY_HEADER = re.compile(r"^updated-dependencies:", re.MULTILINE)
_DEPENDENCY_BLOCK = re.compile(r"[ \t]*\r?\n(.*?)^\.\.\.[ \t]*\r?$", re.MULTILINE | re.DOTALL)
_DEPENDENCY_NAME = re.compile(r"- dependency-name: ([\w./-]+)", re.ASCII)
_DEPENDENCY_FIELD = re.compile(r"  ([a-z-]+): (.+)")
_DEPENDENCY_VALUE = re.compile(r"""(['"]?)([^\s'"]+)\1""")
_SHA = re.compile(r"[0-9a-f]{40}")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){0,2}")


def parse_updates(message: str) -> dict[str, tuple[str, str]]:
    """Extract the old and new versions for each dependency."""
    updates = {}
    for line in message.splitlines():
        match = _GROUP_UPDATE.fullmatch(line) or _SINGLE_UPDATE.fullmatch(line)
        if match is None:
            continue
        name, old, new = match.groups()
        versions = (old, new)
        if name in updates and updates[name] != versions:
            return {}  # A conflicting pair cannot be represented in the mapping.
        updates[name] = versions
    return updates


def listed_dependencies(message: str) -> list[tuple[str, str | None]]:
    """Read the dependency names and optional update types from Dependabot's YAML."""
    dependencies, _ = _parse_dependencies(message)
    return [(dependency["dependency-name"], dependency.get("update-type")) for dependency in dependencies]


def _parse_dependencies(message: str) -> tuple[list[dict[str, str]], str]:
    invalid = [], "Expected one valid updated-dependencies block"
    headers = list(_DEPENDENCY_HEADER.finditer(message))
    if len(headers) != 1:
        return invalid
    block = _DEPENDENCY_BLOCK.match(message, headers[0].end())
    if block is None:
        return invalid
    if "\\" in block[1]:
        return [], "Backslashes are not allowed in updated-dependencies metadata"

    dependencies: list[dict[str, str]] = []
    for line in block[1].splitlines():
        line = line.rstrip()
        if not line:
            continue
        if name := _DEPENDENCY_NAME.fullmatch(line):
            dependencies.append({"dependency-name": name[1]})
            continue

        field = _DEPENDENCY_FIELD.fullmatch(line)
        if field is None or not dependencies:
            return invalid
        key, value = field.groups()
        dependency = dependencies[-1]
        if key in dependency:
            return invalid
        if key in {"dependency-version", "update-type"}:
            scalar = _DEPENDENCY_VALUE.fullmatch(value)
            if scalar is None:
                return invalid
            value = scalar[2]
        dependency[key] = value
    return (dependencies, "") if dependencies else invalid


def classify_update(old: str, new: str) -> str:
    """Classify a version pair or return unknown if it cannot be classified."""
    if old == new:
        return "unknown"
    old_sha = _SHA.fullmatch(old) is not None
    new_sha = _SHA.fullmatch(new) is not None
    if old_sha or new_sha:
        return "sha" if old_sha and new_sha else "unknown"

    old_version = old.removeprefix("v")
    new_version = new.removeprefix("v")
    if not _VERSION.fullmatch(old_version) or not _VERSION.fullmatch(new_version):
        return "unknown"
    old_parts = old_version.split(".")
    new_parts = new_version.split(".")
    try:
        old_numeric = tuple(map(int, (old_parts + ["0", "0"])[:3]))
        new_numeric = tuple(map(int, (new_parts + ["0", "0"])[:3]))
    except ValueError:  # Python limits the length of integers parsed from text.
        return "unknown"
    if new_numeric <= old_numeric:
        return "unknown"

    if old_parts[0] != new_parts[0]:
        return "major"
    if len(old_parts) < 2 or len(new_parts) < 2 or old_parts[1] != new_parts[1]:
        return "minor"
    return "patch"


def _commit_message(commit: dict) -> str | None:
    details = commit.get("commit")
    message = details.get("message") if isinstance(details, dict) else None
    return message if isinstance(message, str) else None


def _has_merge_parents(parents: object) -> bool:
    if not isinstance(parents, list) or len(parents) < 2:
        return False
    shas = set()
    for parent in parents:
        sha = parent.get("sha") if isinstance(parent, dict) else None
        if not isinstance(sha, str) or not _SHA.fullmatch(sha.lower()):
            return False
        shas.add(sha.lower())
    return len(shas) == len(parents)


def eligible(head_ref: str, commits: list[dict]) -> tuple[bool, str]:
    """Check branch, commit history and every update, in that order."""
    if not head_ref.startswith("dependabot/github_actions/"):
        return False, "Not a Dependabot GitHub Actions branch"
    if not isinstance(commits, list) or not all(isinstance(commit, dict) for commit in commits):
        return False, "Expected a JSON list of commit objects"
    if not commits:
        return False, "No commits"
    if len(commits) >= 100:
        return False, "Commit history may be truncated (100 or more commits)"
    first = commits[0]
    author = first.get("author")
    if not isinstance(author, dict) or author.get("login") != "dependabot[bot]":
        return False, "First commit is not from dependabot[bot]"
    for commit in commits[1:]:
        if not _has_merge_parents(commit.get("parents")):
            return False, "Extra non-merge commit or invalid merge parents"
        if _commit_message(commit) is None:
            return False, "Missing merge commit message"

    message = _commit_message(first)
    if message is None:
        return False, "Missing Dependabot commit message"
    dependencies, reason = _parse_dependencies(message)
    if not dependencies:
        return False, reason
    for dependency in dependencies:
        update_type = dependency.get("update-type")
        if update_type is not None and update_type not in {"version-update:semver-patch", "version-update:semver-minor"}:
            name = dependency["dependency-name"]
            return False, f"{name}: unsupported update type {update_type}"

    updates = parse_updates(message)
    if updates.keys() != {dependency["dependency-name"] for dependency in dependencies}:
        return False, "From/to updates do not match the updated-dependencies list"
    for dependency in dependencies:
        name = dependency["dependency-name"]
        old, new = updates[name]
        version = dependency.get("dependency-version")
        if version is not None and version.removeprefix("v") != new.removeprefix("v"):
            return False, f"{name}: dependency-version does not match the target version"
        kind = classify_update(old, new)
        if kind not in {"sha", "minor", "patch"}:
            return False, f"{name}: {kind} update"
    return True, "Every dependency update is minor, patch or SHA-to-SHA"


def main(argv: list[str]) -> int:
    """Print one reason and return the eligibility or usage status."""
    if len(argv) != 2:
        print("Usage: dependabot_automerge.py <head-ref> <commits.json>")
        return 2
    head_ref, commits_path = argv
    try:
        with open(commits_path, encoding="utf-8") as file:
            commits = json.load(file)
    except OSError:
        print("Cannot read commits JSON")
        return 2
    except (ValueError, RecursionError):
        print("Invalid commits JSON")
        return 1

    allowed, reason = eligible(head_ref, commits)
    print(reason)
    return 0 if allowed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
