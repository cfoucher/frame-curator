"""Keep the 2.1.5 release and maintainer links and the live media player reference."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parent.parent


def _section(text: str, start: str, level: str = "## ") -> str:
    begin = text.index(start)
    rest = text[begin + len(start):]
    nxt = re.search(rf"^{re.escape(level)}", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def _check(block: str, where: str) -> None:
    flat = " ".join(block.split())
    assert re.search(r"turn_off.{0,120}sleeping TV.{0,120}error", flat, re.I), where
    assert "continue_on_error" in flat, where
    assert re.search(r"turn_on.{0,80}145\s*s", flat, re.I), where
    assert re.search(r"`off`.{0,60}`unavailable`", flat), where
    assert "tv_reachable" in flat, where


def _media_player_section() -> str:
    reference = (ROOT / "docs/reference.md").read_text(encoding="utf-8")
    return _section(reference, "### Media player", "### ")


def test_changelog_2_1_5_links_to_the_archived_release():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    entry = next(line for line in changelog.splitlines() if line.startswith("- **2.1.5 ("))
    assert "[Release](https://github.com/cfoucher/frame-curator/releases/tag/v2.1.5)" in entry
    _check(_media_player_section(), "docs/reference.md")


def test_release_runbook_link_points_to_the_maintainer_guide():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "[maintainer guide](docs/maintainers.md#release)" in changelog
    notes = (ROOT / "docs/maintainers.md").read_text(encoding="utf-8")
    assert "\n## Release\n" in notes
    _check(_media_player_section(), "docs/reference.md")


def test_reference_media_player_section_has_the_behaviour_changes():
    _check(_media_player_section(), "docs/reference.md")
