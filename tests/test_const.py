"""Unit tests for pure helpers in const.py (resolve_matte)."""
from custom_components.frame_curator.const import (
    DEFAULT_MATTE_COLOR,
    MATTE_STYLE_NONE,
    resolve_matte,
)


def test_default_is_none():
    assert resolve_matte({}) == "none"


def test_style_and_color():
    assert resolve_matte({"matte_style": "modern", "matte_color": "apricot"}) == "modern_apricot"


def test_style_uses_default_color_when_missing():
    assert resolve_matte({"matte_style": "shadowbox"}) == f"shadowbox_{DEFAULT_MATTE_COLOR}"


def test_explicit_none_style_disables_matte_even_with_color():
    assert resolve_matte({"matte_style": MATTE_STYLE_NONE, "matte_color": "apricot"}) == "none"
