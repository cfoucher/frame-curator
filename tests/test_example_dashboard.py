"""The example dashboard agrees with the reference and the entities it shows."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from custom_components.frame_curator.sensor import ATTR_NEXT_PHOTO_TEXT

ROOT = Path(__file__).parent.parent
OUR_CARDS = {"custom:frame-curator-card", "custom:frame-curator-interval-row", "custom:frame-curator-rule-row"}
REQUIRED_HACS_CARDS = {"custom:vertical-stack-in-card"}


def _mappings(node):
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from _mappings(item)


def _dashboard() -> dict:
    text = (ROOT / "examples/frame-art-dashboard.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _example() -> list[dict]:
    return list(_mappings(_dashboard()))


def test_example_uses_only_standard_cards_our_three_elements_and_required_hacs_card():
    types = {node["type"] for node in _example() if isinstance(node.get("type"), str)}
    assert {name for name in types if name.startswith("custom:")} == OUR_CARDS | REQUIRED_HACS_CARDS


def test_example_shows_the_rule_in_the_rule_row_on_the_library_cards_view():
    views = [list(_mappings(view)) for view in _dashboard()["views"]]
    [(row, view)] = [
        (node, view)
        for view in views
        for node in view
        if node.get("entity") == "text.YOUR_FRAME_rotation_rule"
    ]
    assert row == {
        "type": "custom:frame-curator-rule-row",
        "entity": "text.YOUR_FRAME_rotation_rule",
        "frame": "media_player.YOUR_FRAME",
        "name": "Rotation rule",
    }
    cards = [node for node in view if node.get("type") == "custom:frame-curator-card"]
    assert [card["frame"] for card in cards] == [row["frame"]]


def test_example_now_showing_matches_the_live_stack_with_rounded_photo_corners():
    stack = next(
        node for node in _example() if node.get("type") == "custom:vertical-stack-in-card"
    )
    assert [card["type"] for card in stack["cards"]] == [
        "picture-elements",
        "markdown",
        "entities",
    ]
    assert "media_player.YOUR_FRAME" in stack["cards"][1]["content"]
    assert stack["cards"][2]["entities"] == [
        {
            "entity": "switch.YOUR_FRAME_art_mode",
            "name": "Art Mode",
            "icon": "mdi:image-frame",
        }
    ]
    root_css = stack["card_mod"]["style"]["."]
    assert "overflow: hidden !important" in root_css
    assert "border-radius: var(--ha-card-border-radius, 12px) !important" in root_css


def _prerequisite_text(path: str, start: str, end: str) -> str:
    text = (ROOT / path).read_text(encoding="utf-8")
    begin = text.index(start)
    block = text[begin : text.index(end, begin)]
    lines = []
    for line in block.splitlines():
        line = re.sub(r"^\s*(?:#+|(?:-|\*(?!\*))|\d+\.)\s*", "", line)
        line = line.replace("**", "").replace("`", "")
        lines.append(line.strip())
    return " ".join(" ".join(lines).split())


def test_example_dashboard_docs_list_the_marketplace_prerequisites():
    documents = {
        "docs/use.md": _prerequisite_text(
            "docs/use.md",
            "### Install the example prerequisites",
            "Then set up the dashboard:",
        ),
        "README.md": _prerequisite_text(
            "README.md",
            "3. Install the two frontend components",
            "Repeat the TV steps",
        ),
        "examples/frame-art-dashboard.yaml": _prerequisite_text(
            "examples/frame-art-dashboard.yaml",
            "# Prerequisites:",
            "# Create one dashboard",
        ),
    }
    for text in (
        "Vertical Stack In Card",
        "ofekashery/vertical-stack-in-card",
        "custom:vertical-stack-in-card",
        "card-mod",
        "thomasloven/lovelace-card-mod",
        "Settings → Marketplace",
        "select Install",
    ):
        for name, document in documents.items():
            assert text in document, f"{name}: {text}"
    for name, document in documents.items():
        assert "select Download" not in document, name
        assert "HACS" not in document, name


def test_readme_marketplace_install_uses_install():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    marketplace = readme.split("### Home Assistant Marketplace", 1)[1].split(
        "### Manual install", 1
    )[0]
    assert "select **Install**" in marketplace
    assert "select **Download**" not in marketplace


def test_example_label_reads_the_sensors_text_attribute():
    label = [
        node
        for node in _example()
        if node.get("entity") == "sensor.YOUR_FRAME_playlist" and "attribute" in node
    ]
    assert [node["attribute"] for node in label] == [ATTR_NEXT_PHOTO_TEXT] * 2
    # Any other value here leaves an empty pill on the picture.
    assert [node["state_not"] for node in label if "condition" in node] == ["unknown"]
    reference = (ROOT / "docs/reference.md").read_text(encoding="utf-8")
    assert f"attribute: {ATTR_NEXT_PHOTO_TEXT}" in reference
    assert "state_not: unknown" in reference
