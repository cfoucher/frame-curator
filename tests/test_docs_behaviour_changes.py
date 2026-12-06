"""2.1.5 review: the media player's behaviour changes are documented where
users look (CHANGELOG, release notes, the README's media player entry)."""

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


def test_changelog_2_1_5_has_a_behaviour_changes_subsection():
    entry = _section((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), "## 2.1.5")
    assert "### Behaviour changes" in entry
    _check(_section(entry, "### Behaviour changes", "#"), "CHANGELOG")


def test_release_notes_2_1_5_have_the_behaviour_changes():
    notes = _section((ROOT / "docs/local/release.md").read_text(encoding="utf-8"), "## 2.1.5")
    assert "Behaviour changes" in notes
    _check(notes, "release.md")


def test_readme_media_player_entry_has_the_behaviour_changes():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    row = next(line for line in readme.splitlines() if line.startswith("| `media_player.samsung_frame`"))
    _check(row, "README media player")
