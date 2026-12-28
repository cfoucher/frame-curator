"""3.0.0: the integration is ``frame_curator`` everywhere (spec tests A7, A9, A11, A12).

The old names are built by concatenation here, so this file does not trip
its own grep guard.
"""

from __future__ import annotations

import ast
import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from awesomeversion import AwesomeVersion, AwesomeVersionStrategy

from custom_components.frame_curator import bridge, share_api, share_client
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.const import CLIENT_NAME, DOMAIN
from custom_components.frame_curator.curator import ContentCurator

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "frame_curator"

OLD_DOMAIN = "samsung_frame_" + "art_director"
OLD_DB_DIR = "samsung_frame_" + "director"
OLD_PRODUCT = "Art" + " Director"
OLD_CARD = "frame-art" + "-browser"
CREDIT = "Samsung Frame " + OLD_PRODUCT
OLD_NAMES = re.compile("|".join(map(re.escape, (OLD_DOMAIN, OLD_DB_DIR, OLD_PRODUCT, OLD_CARD))), re.IGNORECASE)

# A11 allow-list.
# Whole files that may name the old integration: the history and the ADR.
ALLOWED_FILES = {"CHANGELOG.md", "docs/adr/0002-domain-rename-clean-install.md"}
# Fork credits keep the original project's name: exactly these many lines,
# and each may name nothing old except the credit itself.
CREDIT_LINES = {"THIRD_PARTY_NOTICES.md": 1, "README.md": 2, "info.md": 1}
# Only the config flow needs the version 2 domain and folder names for refusal.
LEGACY_CONSTANTS = re.compile(r"^LEGACY_[A-Z_]+ = ")
# The version 2 refusal quotes this exact 4.9.0 config flow option.
LEGACY_LIBRARY_OPTION = f'"Use the existing Frame {OLD_PRODUCT} library data"'
# The hand-installed card copy that frontend.py removes, and the
# card_resource_manual repair hint that tells YAML users to remove it.
LOCAL_CARD_PATH = re.compile(r"^LOCAL_CARD_URL_PATH = ")
CARD_RESOURCE_HINT = re.compile(r'^\s*"description": ".*\{url\}.*' + re.escape(OLD_CARD) + r'\.js')
STRINGS_FILES = {
    "custom_components/frame_curator/strings.json",
    "custom_components/frame_curator/translations/en.json",
    "custom_components/frame_curator/translations/de.json",
}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "htmlcov"}


def _skipped_dir(name: str) -> bool:
    # Any virtualenv (.venv, .venv-ha-current, ...) and the caches.
    return name in SKIP_DIRS or name.startswith(".venv")


def _walked_files(root: Path) -> list[str]:
    """Every file under ``root`` except virtualenvs, caches and ``.git``."""
    found: list[str] = []
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not _skipped_dir(d))
        found.extend(Path(directory, name).relative_to(root).as_posix() for name in sorted(files))
    return found


def _tracked_files(root: Path) -> list[str] | None:
    """The git-tracked files under ``root``, or None when git cannot say.

    Only the repository's tracked files are scanned, so local virtualenvs
    inside the working copy (hundreds of MB) never are. Commit or ``git add``
    a new file for the guard to see it. A ``root`` that is not its own
    work tree (the planted-name test's tmp_path) falls back to the walk.
    """
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
        if Path(top).resolve() != root.resolve():
            return None
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return sorted({rel for rel in listed.split("\0") if rel})


def _text_files(root: Path):
    files = _tracked_files(root)
    if files is None:
        files = _walked_files(root)
    for rel in files:
        path = root / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue  # binary (images, coverage data), or deleted but still in the index
        yield rel, text


def _stray_old_names(root: Path = ROOT, credit_lines: dict[str, int] = CREDIT_LINES) -> list[str]:
    stray: list[str] = []
    credits: dict[str, int] = {}
    for rel, text in _text_files(root):
        if rel in ALLOWED_FILES:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if not OLD_NAMES.search(line):
                continue
            if rel in credit_lines and CREDIT in line and not OLD_NAMES.search(line.replace(CREDIT, "")):
                credits[rel] = credits.get(rel, 0) + 1
                continue
            if rel == "custom_components/frame_curator/const.py" and LEGACY_CONSTANTS.match(line):
                continue
            if rel == "custom_components/frame_curator/stored_format.py" and not OLD_NAMES.search(
                line.replace(LEGACY_LIBRARY_OPTION, "", 1)
            ):
                continue
            if rel in STRINGS_FILES and CARD_RESOURCE_HINT.match(line):
                continue
            if rel == "custom_components/frame_curator/frontend.py" and LOCAL_CARD_PATH.match(line):
                continue
            stray.append(f"{rel}:{number}: {line.strip()}")
    for rel, expected in credit_lines.items():
        if credits.get(rel, 0) != expected:
            stray.append(f"{rel}: {credits.get(rel, 0)} credit lines, expected {expected}")
    return stray


def test_a11_no_old_names_outside_the_allow_list():
    assert _stray_old_names() == []


def test_a11_guard_catches_a_stray_name(tmp_path):
    """The guard is not vacuous: planted old names and a non-credit line are reported."""
    (tmp_path / "planted.md").write_text(f"see {OLD_DOMAIN}.process_inbox\ntype: custom:{OLD_CARD}\n", encoding="utf-8")
    (tmp_path / "info.md").write_text(f"{CREDIT}\n{CREDIT}, see {OLD_DB_DIR}\n", encoding="utf-8")
    stray = _stray_old_names(tmp_path, {"info.md": 1})
    assert any(line.startswith("planted.md:1:") for line in stray)
    assert any(line.startswith("planted.md:2:") for line in stray)
    assert any(line.startswith("info.md:2:") for line in stray)
    assert not any(line.startswith("info.md:1:") for line in stray)


def test_a11_guard_without_git_skips_virtualenvs(tmp_path):
    """The fallback walk skips every .venv* and the caches, and still scans the rest."""
    for skipped in (".venv", ".venv-ha-current", "node_modules", "__pycache__", ".git"):
        (tmp_path / skipped).mkdir()
        (tmp_path / skipped / "x.py").write_text(f"{OLD_DOMAIN}\n", encoding="utf-8")
    (tmp_path / "planted.md").write_text(f"{OLD_DOMAIN}\n", encoding="utf-8")
    stray = _stray_old_names(tmp_path, {})
    assert stray == [f"planted.md:1: {OLD_DOMAIN}"]


def test_a11_guard_scans_git_files_only(tmp_path):
    """In a work tree only tracked (indexed) files are scanned: a virtualenv is not."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".venv-ha-current").mkdir()
    (tmp_path / ".venv-ha-current" / "old.py").write_text(f"{OLD_DOMAIN}\n", encoding="utf-8")
    (tmp_path / "tracked.md").write_text(f"ok\ntype: custom:{OLD_CARD}\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "tracked.md"], check=True)
    assert _tracked_files(tmp_path) == ["tracked.md"]
    assert _stray_old_names(tmp_path, {}) == [f"tracked.md:2: type: custom:{OLD_CARD}"]


def test_domain_manifest_and_version():
    manifest = json.loads((PACKAGE / "manifest.json").read_text(encoding="utf-8"))
    assert DOMAIN == "frame_curator"
    assert manifest["domain"] == "frame_curator"
    assert manifest["name"] == "Frame Curator"
    assert AwesomeVersion(manifest["version"]).strategy == AwesomeVersionStrategy.SEMVER
    hacs = json.loads((ROOT / "hacs.json").read_text(encoding="utf-8"))
    assert hacs["name"] == "Frame Curator"


def test_a9_runtime_and_pairing_present_the_same_client_name(hass):
    """Pairing and the runtime remote channel must use one name, or the TV re-prompts."""
    assert CLIENT_NAME == "Frame Curator"
    assert bridge.CLIENT_NAME == CLIENT_NAME
    client = SamsungFrameClient(hass, "192.0.2.10", token="SAVED", port=8002)
    tv = client._make_tv()
    url = tv._format_websocket_url("samsung.remote.control")
    name = parse_qs(urlsplit(url).query)["name"][0]
    assert base64.b64decode(name).decode() == CLIENT_NAME


def test_a7_share_api_only_under_the_new_prefix():
    assert share_api.URL_PREFIX == "/api/frame_curator/share"
    assert share_client.SHARE_PATH == share_api.URL_PREFIX
    views = [share_api.ShareLibraryView, share_api.ShareImageView, share_api.ShareThumbView]
    for view in views:
        assert view.url.startswith("/api/frame_curator/share/")
        assert view.name.startswith("api:frame_curator:share:")
    assert OLD_DOMAIN not in (PACKAGE / "share_api.py").read_text(encoding="utf-8")


def test_a12_notifications_are_titled_frame_curator():
    tree = ast.parse((PACKAGE / "__init__.py").read_text(encoding="utf-8"))
    titles = [
        kw.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "async_create"
        for kw in node.keywords
        if kw.arg == "title" and isinstance(kw.value, ast.Constant)
    ]
    assert len(titles) == 6
    assert set(titles) == {"Frame Curator"}


def test_a12_missing_ai_key_points_at_frame_curator(hass):
    entry = SimpleNamespace(options={"ai_provider": "gemini", "gemini_api_key": ""})
    curator = ContentCurator(hass, entry, api=None)
    analyzer, key, error = curator._build_analyzer()
    assert analyzer is None
    assert error == (
        "No Google Gemini API key configured. Add it in Settings > Devices & services > "
        "Frame Curator > Frame Curator library > Configure."
    )
