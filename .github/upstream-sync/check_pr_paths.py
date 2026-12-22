"""Check the trees an upstream-sync PR changes without checking out its head."""

import argparse
import json
import os
import subprocess
import sys

LOCK_SUFFIXES = (".lock", "-lock.json", "-lock.yaml", "-lock.yml")
DENIED_NAMES = {
    ".gitmodules", "npm-shrinkwrap.json", "package.json", "pyproject.toml",
    "setup.cfg", "setup.py", "tox.ini",
}


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def _manifest_requirements(commit: str, path: str) -> list[str]:
    manifest = json.loads(_git("cat-file", "blob", f"{commit}:{path}"))
    if not isinstance(manifest, dict):
        raise ValueError("expected a JSON object")
    requirements = manifest.get("requirements", [])
    if not isinstance(requirements, list) or not all(isinstance(item, str) for item in requirements):
        raise ValueError("expected a list of requirements")
    return requirements


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    args = parser.parse_args()

    ancestor = _git("merge-base", args.base, args.head).decode("ascii").strip()
    changes = _git("diff", "--name-status", "--no-renames", "-z", ancestor, args.head, "--")
    fields = iter(changes.split(b"\0")[:-1])
    denied = []
    for status, raw_path in zip(fields, fields, strict=True):
        path = os.fsdecode(raw_path)
        name = path.rsplit("/", 1)[-1]
        if (
            path.split("/", 1)[0] in {".github", "tools"}
            or name.lower().startswith("requirements")
            or (name.startswith("constraints") and name.endswith(".txt"))
            or name.endswith(LOCK_SUFFIXES)
            or name in DENIED_NAMES
            or path == "conftest.py"
            or (name == "conftest.py" and path.startswith("tests/"))
        ):
            denied.append(repr(path))
        elif name == "manifest.json":
            try:
                before = [] if status == b"A" else _manifest_requirements(ancestor, path)
                after = [] if status == b"D" else _manifest_requirements(args.head, path)
            except (ValueError, subprocess.CalledProcessError):
                denied.append(f"{path!r} (could not check requirements)")
            else:
                if before != after:
                    denied.append(f"{path!r} (requirements changed)")
    if denied:
        print("Upstream sync cannot change these paths:", *denied, sep="\n  ", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
