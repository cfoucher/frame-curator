"""The example dashboard agrees with the reference and the entities it shows."""

from __future__ import annotations

from pathlib import Path

import yaml

from custom_components.frame_curator.sensor import ATTR_NEXT_PHOTO_TEXT

ROOT = Path(__file__).parent.parent
OUR_CARDS = {"custom:frame-curator-card", "custom:frame-curator-interval-row"}


def _mappings(node):
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from _mappings(item)


def _example() -> list[dict]:
    text = (ROOT / "examples/frame-art-dashboard.yaml").read_text(encoding="utf-8")
    return list(_mappings(yaml.safe_load(text)))


def test_example_uses_only_standard_cards_and_our_two_elements():
    types = {node["type"] for node in _example() if isinstance(node.get("type"), str)}
    assert {name for name in types if name.startswith("custom:")} == OUR_CARDS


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
