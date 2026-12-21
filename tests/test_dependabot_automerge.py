"""Tests for the Dependabot Actions auto-merge classifier."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "tools" / "dependabot_automerge.py"
_spec = importlib.util.spec_from_file_location("dependabot_automerge", _PATH)
dam = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dam)

BRANCH = "dependabot/github_actions/github-actions-0123456789"

GRANOLA_38 = """Bump actions/checkout from 6 to 7 in the actions group

Bumps the actions group with 1 update: [actions/checkout](https://github.com/actions/checkout).


Updates `actions/checkout` from 6 to 7
- [Release notes](https://github.com/actions/checkout/releases)
- [Changelog](https://github.com/actions/checkout/blob/main/CHANGELOG.md)
- [Commits](https://github.com/actions/checkout/compare/v6...v7)

---
updated-dependencies:
- dependency-name: actions/checkout
  dependency-version: '7'
  dependency-type: direct:production
  update-type: version-update:semver-major
  dependency-group: actions
...

Signed-off-by: dependabot[bot] <support@github.com>"""

UPSTREAM_58 = """build(deps): bump the github-actions group across 1 directory with 2 updates (#58)

Bumps the github-actions group with 2 updates in the / directory: [actions/setup-python](https://github.com/actions/setup-python) and [home-assistant/actions/hassfest](https://github.com/home-assistant/actions).


Updates `actions/setup-python` from 7.0.0 to 7.1.0
- [Release notes](https://github.com/actions/setup-python/releases)
- [Commits](https://github.com/actions/setup-python/compare/5fda3b95a4ea91299a34e894583c3862153e4b97...6d4fd22b20465ccc0f7354476588e8df7c9ca0e0)

Updates `home-assistant/actions/hassfest` from 58bff37c8947f690ace498be413a9b78d6f30f93 to 9e9565e68f5a70d874202871f4c4064d23814235
- [Release notes](https://github.com/home-assistant/actions/releases)
- [Commits](https://github.com/home-assistant/actions/compare/58bff37c8947f690ace498be413a9b78d6f30f93...9e9565e68f5a70d874202871f4c4064d23814235)

---
updated-dependencies:
- dependency-name: actions/setup-python
  dependency-version: 7.1.0
  dependency-type: direct:production
  update-type: version-update:semver-minor
  dependency-group: github-actions
- dependency-name: home-assistant/actions/hassfest
  dependency-version: 9e9565e68f5a70d874202871f4c4064d23814235
  dependency-type: direct:production
  dependency-group: github-actions
...

Signed-off-by: dependabot[bot] <support@github.com>
Co-authored-by: dependabot[bot] <49699333+dependabot[bot]@users.noreply.github.com>"""

SINGLE_MINOR = """Bump actions/setup-python from 7.0.0 to 7.1.0

Bumps [actions/setup-python](https://github.com/actions/setup-python) from 7.0.0 to 7.1.0.

---
updated-dependencies:
- dependency-name: actions/setup-python
  dependency-version: 7.1.0
  dependency-type: direct:production
  update-type: version-update:semver-minor
...

Signed-off-by: dependabot[bot] <support@github.com>"""

GROUP_WITH_MAJOR = UPSTREAM_58.replace("\n---\n", "\nUpdates `actions/checkout` from 6 to 7\n\n---\n").replace(
    "\n...\n", "\n- dependency-name: actions/checkout\n  dependency-version: '7'\n...\n"
)

VERSION_TO_SHA = UPSTREAM_58.replace("from 58bff37c8947f690ace498be413a9b78d6f30f93 to", "from 7.0.0 to")
MISSING_FROM_TO = UPSTREAM_58.replace("Updates `home-assistant/actions/hassfest` from", "Changes `home-assistant/actions/hassfest` from")


def commit(message, login="dependabot[bot]", parents=1) -> dict:
    return {
        "author": {"login": login},
        "commit": {"message": message},
        "parents": [{"sha": f"{index:040x}"} for index in range(parents)],
    }


def test_classify_update():
    assert dam.classify_update("7.0.0", "7.1.0") == "minor"
    assert dam.classify_update("7", "7.1") == "minor"
    assert dam.classify_update("7.0", "7.1") == "minor"
    assert dam.classify_update("v7.0.1", "v7.0.2") == "patch"
    assert dam.classify_update("6", "7") == "major"
    assert dam.classify_update("7", "7.0.1") == "minor"
    assert dam.classify_update("58bff37c8947f690ace498be413a9b78d6f30f93", "9e9565e68f5a70d874202871f4c4064d23814235") == "sha"
    assert dam.classify_update("7.0.0", "9e9565e68f5a70d874202871f4c4064d23814235") == "unknown"
    assert dam.classify_update("7.0.0", "7.0.0") == "unknown"
    assert dam.classify_update("main", "master") == "unknown"
    assert dam.classify_update("7.0.0", "7.1.0.1") == "unknown"
    assert dam.classify_update("7.01.0", "7.1.1") == "unknown"


@pytest.mark.parametrize(
    ("old", "new"),
    [("v7.1.0", "7.1.0"), ("7.1.1", "7.1.0"), ("7.2.0", "7.1.0"), ("7", "7.0.0")],
)
def test_non_increasing_version_is_unknown(old, new):
    assert dam.classify_update(old, new) == "unknown"


def test_grouped_minor_and_sha_is_eligible():
    assert dam.eligible(BRANCH, [commit(UPSTREAM_58)])[0] is True


def test_single_minor_is_eligible():
    assert dam.eligible(BRANCH, [commit(SINGLE_MINOR)])[0] is True


def test_downgrade_without_update_type_waits():
    message = SINGLE_MINOR.replace("from 7.0.0 to", "from 7.2.0 to").replace("  update-type: version-update:semver-minor\n", "")
    ok, reason = dam.eligible(BRANCH, [commit(message)])
    assert not ok and "unknown" in reason


def test_major_waits():
    ok, reason = dam.eligible(BRANCH, [commit(GRANOLA_38)])
    assert not ok and "major" in reason


def test_major_update_type_waits_even_with_minor_versions():
    message = SINGLE_MINOR.replace("version-update:semver-minor", "version-update:semver-major")
    assert dam.eligible(BRANCH, [commit(message)])[0] is False


@pytest.mark.parametrize(
    ("original", "escaped"),
    [
        ("dependency-name: actions/setup-python", r'dependency-name: "actions/setup-\u0070ython"'),
        ("dependency-version: 7.1.0", r'dependency-version: "7.1.\u0030"'),
        ("update-type: version-update:semver-minor", r'update-type: "version-update:semver-\u006dajor"'),
    ],
)
def test_backslash_in_dependency_metadata_waits(original, escaped):
    message = SINGLE_MINOR.replace(original, escaped)
    ok, reason = dam.eligible(BRANCH, [commit(message)])
    assert not ok
    assert "backslash" in reason.lower()


def test_unknown_update_type_waits():
    message = SINGLE_MINOR.replace("version-update:semver-minor", "version-update:unknown")
    assert dam.eligible(BRANCH, [commit(message)])[0] is False


def test_patch_update_type_is_eligible():
    message = SINGLE_MINOR.replace("7.1.0", "7.0.1").replace("version-update:semver-minor", "version-update:semver-patch")
    assert dam.eligible(BRANCH, [commit(message)])[0] is True


def test_group_with_one_major_waits():
    assert dam.eligible(BRANCH, [commit(GROUP_WITH_MAJOR)])[0] is False


def test_version_to_sha_waits():
    assert dam.eligible(BRANCH, [commit(VERSION_TO_SHA)])[0] is False


def test_listed_dependency_without_from_to_waits():
    assert dam.eligible(BRANCH, [commit(MISSING_FROM_TO)])[0] is False


def test_body_dependency_omitted_from_metadata_waits():
    message = UPSTREAM_58.replace("\n---\n", "\nUpdates `actions/checkout` from 6 to 7\n\n---\n")
    assert dam.eligible(BRANCH, [commit(message)])[0] is False


def test_second_updated_dependencies_block_waits():
    message = UPSTREAM_58.replace(
        "\n...\n",
        "\n...\n\n---\nupdated-dependencies:\n- dependency-name: actions/setup-python\n  dependency-version: 7.1.0\n...\n",
    )
    assert dam.eligible(BRANCH, [commit(message)])[0] is False


def test_metadata_version_conflicting_with_body_waits():
    message = SINGLE_MINOR.replace("dependency-version: 7.1.0", "dependency-version: 8.0.0")
    assert dam.eligible(BRANCH, [commit(message)])[0] is False


def test_quoted_metadata_version_with_v_prefix_is_eligible():
    message = SINGLE_MINOR.replace("dependency-version: 7.1.0", "dependency-version: 'v7.1.0'")
    assert dam.eligible(BRANCH, [commit(message)])[0] is True


def test_no_updated_dependencies_block_waits():
    message = "Bump something\n\nSigned-off-by: dependabot[bot]"
    assert dam.eligible(BRANCH, [commit(message)])[0] is False


def test_malformed_dependency_list_waits():
    message = UPSTREAM_58.replace("- dependency-name: home-assistant", "- renamed-key: home-assistant")
    assert dam.eligible(BRANCH, [commit(message)])[0] is False


def test_conflicting_update_lines_wait():
    message = UPSTREAM_58.replace(
        "Updates `actions/setup-python` from 7.0.0 to 7.1.0",
        "Updates `actions/setup-python` from 7.0.0 to 8.0.0\nUpdates `actions/setup-python` from 7.0.0 to 7.1.0",
    )
    assert dam.eligible(BRANCH, [commit(message)])[0] is False


def test_merge_commits_after_dependabot_are_allowed():
    assert dam.eligible(BRANCH, [commit(UPSTREAM_58), commit("Merge branch 'main'", "cfoucher-bot[bot]", 2)])[0] is True


def test_extra_non_merge_commit_waits():
    assert dam.eligible(BRANCH, [commit(UPSTREAM_58), commit("tweak", "cfoucher", 1)])[0] is False


@pytest.mark.parametrize(
    "parents",
    [
        [None, None],
        [{"sha": "a" * 40}, {}],
        [{"sha": "a" * 40}, {"sha": "a" * 40}],
        [{"sha": "a" * 40}, {"sha": "A" * 40}],
        [{"sha": "a" * 40}, {"sha": "z" * 40}],
        [{"sha": "a" * 40}, {"sha": "b" * 39}],
    ],
)
def test_malformed_merge_parents_wait(parents):
    merge = commit("Merge branch 'main'", "cfoucher-bot[bot]", 2)
    merge["parents"] = parents
    assert dam.eligible(BRANCH, [commit(UPSTREAM_58), merge])[0] is False


def test_potentially_truncated_commit_history_waits():
    merge = commit("Merge branch 'main'", "cfoucher-bot[bot]", 2)
    assert dam.eligible(BRANCH, [commit(UPSTREAM_58), *([merge] * 98)])[0] is True
    for count in (100, 101):
        commits = [commit(UPSTREAM_58), *([merge] * (count - 1))]
        ok, reason = dam.eligible(BRANCH, commits)
        assert not ok and "truncated" in reason


def test_first_commit_not_from_dependabot_waits():
    assert dam.eligible(BRANCH, [commit(UPSTREAM_58, "cfoucher")])[0] is False


def test_missing_author_waits():
    entry = commit(UPSTREAM_58)
    entry["author"] = None
    assert dam.eligible(BRANCH, [entry])[0] is False
    del entry["author"]
    assert dam.eligible(BRANCH, [entry])[0] is False


def test_non_actions_branch_waits():
    assert dam.eligible("dependabot/pip/python-8a678f76b4", [commit(UPSTREAM_58)])[0] is False


def test_no_commits_waits():
    assert dam.eligible(BRANCH, [])[0] is False


def test_cli_exit_codes(tmp_path):
    eligible_file = tmp_path / "eligible.json"
    eligible_file.write_text(json.dumps([commit(UPSTREAM_58)]), encoding="utf-8")
    ineligible_file = tmp_path / "ineligible.json"
    ineligible_file.write_text(json.dumps([commit(GRANOLA_38)]), encoding="utf-8")

    for args, exit_code in [([eligible_file], 0), ([ineligible_file], 1), ([], 2)]:
        result = subprocess.run([sys.executable, _PATH, BRANCH, *args], capture_output=True, text=True, check=False)
        assert result.returncode == exit_code
        lines = result.stdout.splitlines()
        assert len(lines) == 1
        assert lines[0].strip()
        assert result.stderr == ""


@pytest.mark.parametrize(
    "commits",
    [
        {},
        [None],
        [{"author": {"login": "dependabot[bot]"}}],
        [{"author": {"login": "dependabot[bot]"}, "commit": {}}],
        [commit(UPSTREAM_58), {"parents": commit("Merge branch 'main'", parents=2)["parents"]}],
    ],
    ids=["not-list", "not-dict", "missing-commit", "missing-message", "missing-merge-commit"],
)
def test_cli_malformed_commit_history_is_ineligible(tmp_path, commits):
    path = tmp_path / "commits.json"
    path.write_text(json.dumps(commits), encoding="utf-8")
    result = subprocess.run([sys.executable, _PATH, BRANCH, path], capture_output=True, text=True, check=False)
    assert result.returncode == 1
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    assert lines[0].strip()
    assert result.stderr == ""
