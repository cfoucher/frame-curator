"""Brand images (2.1.5): the local brand files HA serves for this custom
integration, the README/info header icon and the GitHub social preview."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).parent.parent
COMPONENT = ROOT / "custom_components" / "samsung_frame_art_director"

EXPECTED = {
    COMPONENT / "brand" / "icon.png": (256, 256),
    COMPONENT / "brand" / "icon@2x.png": (512, 512),
    COMPONENT / "brand" / "logo.png": (256, 256),
    COMPONENT / "brand" / "logo@2x.png": (512, 512),
    COMPONENT / "icon.png": (640, 640),
    ROOT / "docs" / "images" / "social-preview.png": (1280, 640),
}


@pytest.mark.parametrize(("path", "size"), EXPECTED.items(), ids=lambda v: getattr(v, "name", str(v)))
def test_brand_image(path, size):
    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.size == size
        assert image.mode in ("RGB", "RGBA")
        # The navy background is kept (no cut-out): an opaque dark corner.
        r, g, b = image.convert("RGB").getpixel((0, 0))
        assert b > r and b > g and max(r, g, b) < 90, (r, g, b)


def test_only_supported_brand_file_names():
    supported = {
        f"{dark}{kind}{scale}.png"
        for dark in ("", "dark_")
        for kind in ("icon", "logo")
        for scale in ("", "@2x")
    }
    names = {p.name for p in (COMPONENT / "brand").iterdir()}
    assert names <= supported, names - supported
    assert {"icon.png", "icon@2x.png"} <= names
