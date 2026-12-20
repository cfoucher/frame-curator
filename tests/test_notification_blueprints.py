"""Check the inputs exposed by the optional notification blueprints."""

from pathlib import Path

import pytest
import yaml

BLUEPRINTS = Path(__file__).resolve().parents[1] / "blueprints/automation/frame_curator"


class BlueprintLoader(yaml.SafeLoader):
    """Read Home Assistant's !input tags as references."""


BlueprintLoader.add_constructor("!input", lambda loader, node: ("input", loader.construct_scalar(node)))


@pytest.mark.parametrize(("name", "domain"), [("tv_health", "binary_sensor"), ("photos_added", "event")])
def test_blueprint_contract(name, domain):
    path = BLUEPRINTS / f"{name}.yaml"
    assert path.is_file(), f"Missing blueprint: {path.name}"
    config = yaml.load(path.read_text(encoding="utf-8"), Loader=BlueprintLoader)
    blueprint = config["blueprint"]
    inputs = blueprint["input"]

    assert blueprint["domain"] == "automation"
    assert blueprint["source_url"].startswith("https://github.com/cfoucher/frame-curator/")
    assert blueprint["source_url"].endswith(f"/blueprints/automation/frame_curator/{name}.yaml")
    assert blueprint["homeassistant"]["min_version"] == "2026.11.0"
    assert inputs["source"]["selector"]["entity"]["filter"][0]["domain"] == domain
    assert "default" not in inputs["source"]
    assert inputs["quiet_enabled"]["default"] is False
    assert inputs["notify_actions"]["selector"] == {"action": {}}
    assert "default" not in inputs["notify_actions"]
    assert config["actions"] == ("input", "notify_actions")
    assert config["mode"] == "queued"
    assert {"title", "message"} <= config["variables"].keys()

    if name == "tv_health":
        assert inputs["source"]["selector"]["entity"]["filter"][0]["device_class"] == "problem"
        assert inputs["notify_recovery"]["default"] is False
    else:
        assert "notify_recovery" not in inputs
