"""Decide if a Dependabot Actions PR qualifies for auto-merge. Fail closed."""

import json
import re
import sys

_GROUP_UPDATE = re.compile(r"Updates `([^`]+)` from (\S+) to (\S+)")
_SINGLE_UPDATE = re.compile(r"Bumps \[([^\]]+)\]\([^)]+\) from (\S+) to (\S+)\.")
_DEPENDENCY_BLOCK = re.compile(r"^updated-dependencies:[ \t]*\r?\n(.*?)^\.\.\.[ \t]*\r?$", re.MULTILINE | re.DOTALL)
_DEPENDENCY_NAME = re.compile(r"- dependency-name: ([\w./-]+)", re.ASCII)
_DEPENDENCY_FIELD = re.compile(r"  ([a-z-]+): (.+)")
_UPDATE_TYPE = re.compile(r"""(['"]?)([\w:-]+)\1""")
_SHA = re.compile(r"[0-9a-f]{40}")
_VERSION_PART = re.compile(r"[0-9]+")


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
    block = _DEPENDENCY_BLOCK.search(message)
    if block is None:
        return []

    dependencies: list[tuple[str, str | None]] = []
    for line in block[1].splitlines():
        line = line.rstrip()
        if not line:
            continue
        if name := _DEPENDENCY_NAME.fullmatch(line):
            dependencies.append((name[1], None))
            continue

        field = _DEPENDENCY_FIELD.fullmatch(line)
        if field is None or not dependencies:
            return []
        if field[1] == "update-type":
            name, previous_type = dependencies[-1]
            update_type = _UPDATE_TYPE.fullmatch(field[2])
            if update_type is None or previous_type is not None:
                return []
            dependencies[-1] = (name, update_type[2])
    return dependencies


def classify_update(old: str, new: str) -> str:
    """Classify a version pair or return unknown if it cannot be classified."""
    if old == new:
        return "unknown"
    old_sha = _SHA.fullmatch(old) is not None
    new_sha = _SHA.fullmatch(new) is not None
    if old_sha or new_sha:
        return "sha" if old_sha and new_sha else "unknown"

    old_parts = old.removeprefix("v").split(".")
    new_parts = new.removeprefix("v").split(".")
    if not all(_VERSION_PART.fullmatch(part) for part in old_parts + new_parts):
        return "unknown"
    if old_parts[0] != new_parts[0]:
        return "major"
    if len(old_parts) < 2 or len(new_parts) < 2 or old_parts[1] != new_parts[1]:
        return "minor"
    return "patch"


def eligible(head_ref: str, commits: list[dict]) -> tuple[bool, str]:
    """Check branch, commit history and every update, in that order."""
    if not head_ref.startswith("dependabot/github_actions/"):
        return False, "Not a Dependabot GitHub Actions branch"
    if not commits:
        return False, "No commits"
    first = commits[0]
    author = first.get("author")
    if not isinstance(author, dict) or author.get("login") != "dependabot[bot]":
        return False, "First commit is not from dependabot[bot]"
    for commit in commits[1:]:
        parents = commit.get("parents")
        if not isinstance(parents, list) or len(parents) < 2:
            return False, "Extra non-merge commit"

    details = first.get("commit")
    message = details.get("message") if isinstance(details, dict) else None
    if not isinstance(message, str):
        return False, "Missing Dependabot commit message"
    dependencies = listed_dependencies(message)
    if not dependencies:
        return False, "No valid updated-dependencies block"
    for name, update_type in dependencies:
        if update_type == "version-update:semver-major":
            return False, f"{name}: semver-major update"

    updates = parse_updates(message)
    for name, _ in dependencies:
        if name not in updates:
            return False, f"{name}: no unambiguous from/to update"
        kind = classify_update(*updates[name])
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
    except (OSError, ValueError):
        print("Cannot read commits JSON")
        return 2
    if not isinstance(commits, list) or not all(isinstance(commit, dict) for commit in commits):
        print("Expected a JSON list of commit objects")
        return 2

    allowed, reason = eligible(head_ref, commits)
    print(reason)
    return 0 if allowed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
