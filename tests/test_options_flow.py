"""Tests for the options flow: section flattening and label coverage."""

import json
import pathlib
from unittest.mock import MagicMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.samsung_frame_art_director.config_flow import (
    OPTION_SECTIONS,
    OptionsFlowHandler,
)
from custom_components.samsung_frame_art_director.const import (
    CONF_ENABLE_ART_SETTINGS,
    DOMAIN,
)
from custom_components.samsung_frame_art_director.number import (
    SamsungFrameBrightness,
)
from custom_components.samsung_frame_art_director.number import (
    async_setup_entry as async_setup_number,
)
from custom_components.samsung_frame_art_director.runtime import (
    SamsungFrameRuntimeData,
)
from custom_components.samsung_frame_art_director.select import (
    SamsungFrameMotionTimerSelect,
)
from custom_components.samsung_frame_art_director.select import (
    async_setup_entry as async_setup_select,
)
from custom_components.samsung_frame_art_director.switch import (
    SamsungFrameBrightnessSensorSwitch,
)
from custom_components.samsung_frame_art_director.switch import (
    async_setup_entry as async_setup_switch,
)

_COMPONENT_DIR = pathlib.Path(__file__).parent.parent / "custom_components" / "samsung_frame_art_director"


@pytest.mark.parametrize("resize_mode", ["crop", "fit"])
async def test_flatten_preserves_entity_managed_keys(hass, resize_mode):
    """Submitting the sectioned form must keep keys managed by entities."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "1.2.3.4"},
        options={
            "matte_style": "modern",
            "slideshow_enabled": True,
            "gemini_api_key": "OLD",
        },
    )
    entry.add_to_hass(hass)

    handler = OptionsFlowHandler(entry)
    handler.hass = hass

    user_input = {
        "image": {"resize_mode": resize_mode},
        "power": {"mac_address": "aa:bb", "use_wol_before_on": True, "use_power_key_on_off": False},
        "advanced": {"diagnostics_verbose": False},
    }

    result = await handler.async_step_init(user_input)

    assert result["type"] == "create_entry"
    data = result["data"]
    # Form values applied
    assert data["resize_mode"] == resize_mode
    assert data["mac_address"] == "aa:bb"
    assert data["use_wol_before_on"] is True
    # Keys not in the form are preserved: entity-managed ones, and AI options
    # stored before they moved to the library entry.
    assert data["matte_style"] == "modern"
    assert data["slideshow_enabled"] is True
    assert data["gemini_api_key"] == "OLD"


async def test_image_fit_lists_the_four_modes_with_smart_the_default(hass):
    """2.1.3: Smart, Center Crop, Fit Black, Fit Blurred; no smart_blur."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "1.2.3.4"}, options={})
    entry.add_to_hass(hass)
    handler = OptionsFlowHandler(entry)
    handler.hass = hass
    result = await handler.async_step_init(None)
    sections = {str(key): value for key, value in result["data_schema"].schema.items()}
    image = sections["image"].schema.schema
    (key, selector), = ((k, v) for k, v in image.items() if str(k) == "resize_mode")
    assert key.default() == "smart"
    options = [(o["value"], o["label"]) for o in selector.config["options"]]
    assert [value for value, _label in options] == ["smart", "crop", "fit", "blur"]
    labels = dict(options)
    assert labels["smart"].startswith("Smart")
    assert labels["crop"].startswith("Center Crop")
    assert labels["fit"].startswith("Fit Black")
    assert labels["blur"].startswith("Fit Blurred")
    assert "blurred sides" not in labels["smart"].lower(), "Smart never blurs"


def test_image_fit_help_text_describes_the_four_modes():
    for fn in ("strings.json", "translations/en.json"):
        data = json.loads((_COMPONENT_DIR / fn).read_text())
        text = data["options"]["step"]["init"]["sections"]["image"]["data_description"]["resize_mode"]
        for name in ("Smart", "Center Crop", "Fit Black", "Fit Blurred"):
            assert name in text, (fn, name)


def test_every_form_key_has_a_label_in_both_translations():
    for fn in ("strings.json", "translations/en.json"):
        data = json.loads((_COMPONENT_DIR / fn).read_text())
        sections = data["options"]["step"]["init"]["sections"]
        assert set(sections) == set(OPTION_SECTIONS), f"{fn}: section keys mismatch"
        for section_key, option_keys in OPTION_SECTIONS.items():
            labels = set(sections[section_key].get("data", {}))
            for key in option_keys:
                assert key in labels, f"{fn}: missing label for {section_key}.{key}"


@pytest.mark.parametrize(
    ("setup_platform", "art_entity_type"),
    [
        (async_setup_number, SamsungFrameBrightness),
        (async_setup_select, SamsungFrameMotionTimerSelect),
        (async_setup_switch, SamsungFrameBrightnessSensorSwitch),
    ],
)
@pytest.mark.parametrize(("option_value", "expected"), [(None, True), (False, False)])
async def test_art_setting_entity_default(
    hass,
    setup_platform,
    art_entity_type,
    option_value,
    expected,
):
    """Art-setting entities default on and remain explicitly disableable."""
    options = {} if option_value is None else {CONF_ENABLE_ART_SETTINGS: option_value}
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "1.2.3.4"},
        options=options,
    )
    client = MagicMock()
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    add_entities = MagicMock()

    await setup_platform(hass, entry, add_entities)

    entities = add_entities.call_args.args[0]
    assert any(isinstance(entity, art_entity_type) for entity in entities) is expected
