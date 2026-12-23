"""Smart crop (2.0.4): focus validation, placement, fingerprint and rendering."""

from __future__ import annotations

import io
import json
import math

import pytest
from PIL import Image

from custom_components.frame_curator import crop
from custom_components.frame_curator.crop import Placement, place

# -- focus validation --------------------------------------------------------


def test_focus_from_ai_converts_gemini_box_to_fractions():
    focus = crop.focus_from_ai([0, 317, 706, 692], "candy canes heart", "gemini-x", "2026-12-03T00:00:00")
    assert focus == {
        "box": [0.317, 0.0, 0.692, 0.706],
        "source": "ai",
        "subject": "candy canes heart",
        "keep_whole": False,
        "model": "gemini-x",
        "at": "2026-12-03T00:00:00",
    }


@pytest.mark.parametrize(
    "box",
    [
        None,
        [1, 2, 3],
        [0, 0, 0, 10],  # ymin == ymax
        [500, 0, 100, 10],  # ymin > ymax
        [0, 600, 10, 500],  # xmin > xmax
        [-1, 0, 10, 10],
        [0, 0, 1001, 10],
        [0, 0, "10", 10],
        [0, 0, float("nan"), 10],
        [0, 0, float("inf"), 10],
        [True, 0, 10, 10],
        "0,0,10,10",
    ],
)
def test_focus_from_ai_rejects_bad_boxes(box):
    assert crop.focus_from_ai(box, "x", "m", "t") is None


def test_parse_focus_round_trip_and_rejections():
    good = {"box": [0.1, 0.2, 0.5, 0.9], "source": "ai", "subject": "s", "model": "m", "at": "t"}
    assert crop.parse_focus(json.dumps(good)) == good
    manual = {"crop": [0.0, 0.1, 1.0, 0.9], "box": [0.1, 0.2, 0.5, 0.9], "source": "manual"}
    assert crop.parse_focus(json.dumps(manual)) == manual
    whole = {"fit": "blur", "source": "manual"}
    assert crop.parse_focus(json.dumps(whole)) == whole
    for bad in (
        None,
        "",
        "not json",
        "[]",
        json.dumps({"source": "ai"}),  # nothing to use
        json.dumps({"box": [0.5, 0.2, 0.4, 0.9], "source": "ai"}),
        json.dumps({"box": [0.1, 0.2, 0.5, 1.2], "source": "ai"}),
        json.dumps({"box": [0.1, 0.2, 0.5, 0.9], "source": "robot"}),
        json.dumps({"fit": "stretch", "source": "manual"}),
        json.dumps({"crop": [0.0, 0.1, 1.0, 0.9], "source": "ai"}),  # crop is manual only
    ):
        assert crop.parse_focus(bad) is None, bad


def test_manual_and_reset_keep_the_ai_box():
    ai = {"box": [0.1, 0.2, 0.5, 0.9], "source": "ai", "subject": "s", "model": "m", "at": "t"}
    manual = crop.manual_focus(ai, window=[0.0, 0.1, 1.0, 0.9], at="t2")
    assert manual == {
        "box": [0.1, 0.2, 0.5, 0.9],
        "subject": "s",
        "model": "m",
        "source": "manual",
        "crop": [0.0, 0.1, 1.0, 0.9],
        "at": "t2",
    }
    whole = crop.manual_focus(ai, whole=True, at="t3")
    assert whole["fit"] == "blur" and "crop" not in whole and whole["box"] == ai["box"]
    assert crop.reset_focus(manual) == {"box": [0.1, 0.2, 0.5, 0.9], "subject": "s", "model": "m", "source": "ai"}
    assert crop.reset_focus({"crop": [0, 0.1, 1, 0.9], "source": "manual"}) is None
    with pytest.raises(ValueError):
        crop.manual_focus(None, window=[0.5, 0.1, 0.4, 0.9], at="t")
    with pytest.raises(ValueError):
        crop.manual_focus(None, at="t")


# -- placement ---------------------------------------------------------------


def _close(a, b):
    return all(math.isclose(x, y, abs_tol=1e-4) for x, y in zip(a, b, strict=True))


def test_fit_and_crop_modes_keep_their_behaviour():
    assert place(3000, 2160, None, "fit") == Placement("letterbox", None)
    centre = place(3000, 2160, {"box": [0.3, 0, 0.7, 0.7], "source": "ai"}, "crop")
    assert centre.kind == "crop"
    h = (3000 * 9 / 16) / 2160
    assert _close(centre.window, (0.0, (1 - h) / 2, 1.0, (1 + h) / 2))


def test_smart_16_9_is_a_plain_resize():
    assert place(3840, 2160, None, "smart") == Placement("resize", None)
    assert place(3820, 2160, None, "smart").kind == "resize"  # within 1%


def test_smart_box_that_fits_centres_and_clamps():
    # The candy-cane heart: 3000x2160, box y 0..0.706 → window y 0..0.781.
    focus = {"box": [0.317, 0.0, 0.692, 0.706], "source": "ai"}
    result = place(3000, 2160, focus, "smart")
    assert result.kind == "crop"
    h = (3000 * 9 / 16) / 2160
    assert _close(result.window, (0.0, 0.0, 1.0, h))  # centred at 0.353, clamped to the top


def test_smart_wide_image_trims_x_around_the_box():
    focus = {"box": [0.7, 0.2, 0.9, 0.8], "source": "ai"}
    result = place(4000, 1500, focus, "smart")
    w = (1500 * 16 / 9) / 4000
    assert result.kind == "crop"
    assert _close(result.window, (1 - w, 0.0, 1.0, 1.0))  # clamped right


def test_smart_box_too_big_for_the_window_crops_even_for_an_artwork():
    # 2.1.3 (user decision 2026-12-05): Smart always fills; keep_whole is
    # stored but no longer used for placement.
    focus = {"box": [0.1, 0.05, 0.9, 0.95], "source": "ai", "keep_whole": True}
    result = place(3000, 2160, focus, "smart")
    h = (3000 * 9 / 16) / 2160
    assert result.kind == "crop"
    assert _close(result.window, (0.0, 0.5 - h / 2, 1.0, 0.5 + h / 2))


def test_smart_without_focus_always_centre_crops():
    # 2.1.3: no trim rule; 8.8% and 21.9% trims are both centre crops.
    for width in (3500, 3000):
        result = place(width, 2160, None, "smart")
        h = (width * 9 / 16) / 2160
        assert result.kind == "crop", width
        assert _close(result.window, (0.0, (1 - h) / 2, 1.0, (1 + h) / 2))
    # A very narrow image (20%+ trimmed) too, and the back-fill's "no box" marker.
    marker = {"source": "ai", "none": True, "model": "m", "at": "t"}
    assert place(2000, 2160, marker, "smart").kind == "crop"
    assert not hasattr(crop, "MAX_BLIND_TRIM"), "the 2.0.4 blur rule is gone"


def test_smart_manual_crop_wins_forced_to_16_9_and_clamped():
    focus = {"box": [0.3, 0.0, 0.7, 0.7], "source": "manual", "crop": [0.0, 0.5, 1.0, 1.4]}
    result = place(3000, 2160, focus, "smart")
    h = (3000 * 9 / 16) / 2160
    assert result.kind == "crop"
    assert _close(result.window, (0.0, 1 - h, 1.0, 1.0))
    whole = {"source": "manual", "fit": "blur", "box": [0.3, 0.0, 0.7, 0.2]}
    assert place(3000, 2160, whole, "smart") == Placement("blur", None)


def test_unknown_size_falls_back_safely():
    assert place(None, None, None, "smart") == Placement("crop", None)
    assert place(0, 100, None, "fit") == Placement("letterbox", None)
    assert place(None, None, None, "blur") == Placement("blur", None)


# -- the four Image fit modes (2.1.3) ------------------------------------------


def test_the_four_modes():
    assert crop.MODES == ("smart", "crop", "fit", "blur")
    assert crop.MODE_BLUR == "blur"


def test_fit_blurred_shows_every_non_16_9_image_whole():
    art = {"box": [0.3, 0.0, 0.6, 0.7], "source": "ai", "keep_whole": False}
    for width, height in ((3000, 2160), (3840, 1659), (2000, 2160), (5000, 2000)):
        assert place(width, height, None, "blur") == Placement("blur", None)
        assert place(width, height, art, "blur") == Placement("blur", None)
    # 16:9 within 1%: a plain resize.
    assert place(3840, 2160, None, "blur") == Placement("resize", None)
    assert place(3820, 2160, art, "blur") == Placement("resize", None)
    # A manual crop does not apply outside Smart (as in Crop and Fit).
    manual = {"source": "manual", "crop": [0.0, 0.0, 1.0, 0.6]}
    assert place(3000, 2160, manual, "blur") == Placement("blur", None)


def test_keep_whole_is_not_used_by_any_mode():
    small_box = {"box": [0.4, 0.4, 0.6, 0.6], "source": "ai"}
    for mode in crop.MODES:
        for width, height in ((3840, 1659), (3000, 2160), (3820, 2160)):
            assert place(width, height, {**small_box, "keep_whole": True}, mode) == place(
                width, height, {**small_box, "keep_whole": False}, mode
            ), (mode, width, height)


def test_a_manual_show_whole_applies_under_smart():
    whole = {"source": "manual", "fit": "blur", "box": [0.3, 0.0, 0.7, 0.2], "keep_whole": False}
    assert place(3000, 2160, whole, "smart") == Placement("blur", None)


def test_an_artwork_fingerprint_differs_between_smart_and_fit_blurred():
    art = {"box": [0.0, 0.0, 1.0, 1.0], "source": "ai", "keep_whole": True}
    smart = crop.fingerprint(place(3000, 2160, art, "smart"), "smart")
    blur = crop.fingerprint(place(3000, 2160, art, "blur"), "blur")
    assert smart != blur
    # 2.1.1's Smart blurred this artwork; 2.1.3 crops it, so the fingerprint
    # changes and the TV copy is uploaded again once.
    old_smart = crop.fingerprint(Placement("blur", None), "smart")
    assert smart != old_smart


def test_fit_blurred_uploads_are_never_legacy_current():
    assert crop.legacy_current(Placement("blur", None), "blur", 3000, 2160) is False
    assert crop.legacy_current(Placement("resize", None), "blur", 3840, 2160) is True


def test_fingerprint_changes_with_the_decision_and_the_mode():
    a = crop.fingerprint(place(3000, 2160, None, "smart"), "smart")
    b = crop.fingerprint(place(3000, 2160, {"box": [0.3, 0, 0.7, 0.7], "source": "ai"}, "smart"), "smart")
    c = crop.fingerprint(place(3000, 2160, None, "fit"), "fit")
    assert len({a, b, c}) == 3
    assert crop.fingerprint(place(3000, 2160, None, "smart"), "smart") == a


# -- rendering ---------------------------------------------------------------


def _image(width, height, color=(200, 40, 40)):
    return Image.new("RGB", (width, height), color)


def test_render_blur_fills_3840x2160_with_a_darker_blurred_background():
    image = Image.new("RGB", (1500, 1080), (240, 240, 240))
    out = crop.render(image, Placement("blur", None))
    assert out.size == (3840, 2160)
    side = out.getpixel((40, 1080))
    centre = out.getpixel((1920, 1080))
    assert centre == pytest.approx((240, 240, 240), abs=3)
    assert side[0] < 200, "the side is the darkened background, not black or the image"
    assert side[0] > 60


def test_render_crop_and_letterbox_and_resize_sizes():
    image = _image(3000, 2160)
    assert crop.render(image, Placement("crop", (0.0, 0.0, 1.0, 0.78))).size == (3840, 2160)
    letter = crop.render(image, Placement("letterbox", None))
    assert letter.size == (3840, 2160) and letter.getpixel((5, 1080)) == (0, 0, 0)
    assert crop.render(_image(1920, 1080), Placement("resize", None)).size == (3840, 2160)


def test_render_crop_window_none_is_the_centre_crop():
    image = Image.new("RGB", (3000, 2160))
    # Top half red, bottom half blue: a centre crop keeps both.
    image.paste((255, 0, 0), (0, 0, 3000, 1080))
    image.paste((0, 0, 255), (0, 1080, 3000, 2160))
    out = crop.render(image, Placement("crop", None))
    assert out.getpixel((1920, 10))[0] > 200 and out.getpixel((1920, 2150))[2] > 200


@pytest.mark.parametrize("source_size", [(16000, 8), (8, 16000)])
@pytest.mark.parametrize(
    ("mode", "focus", "known_size"),
    [
        ("smart", {"source": "ai", "box": [0.1, 0.1, 0.3, 0.3]}, True),
        ("smart", {"source": "manual", "crop": [0.1, 0.1, 0.3, 0.3]}, True),
        ("smart", {"source": "manual", "fit": "blur"}, True),
        ("crop", None, True),
        ("fit", None, True),
        ("blur", None, True),
        ("smart", None, False),
        ("resize", None, True),
    ],
)
def test_render_extreme_aspect_ratios_bounds_intermediates(monkeypatch, source_size, mode, focus, known_size):
    image = _image(*source_size)
    placement = (
        Placement("resize", None)
        if mode == "resize"
        else place(*(source_size if known_size else (None, None)), focus, mode)
    )
    original_resize = Image.Image.resize
    original_crop = Image.Image.crop
    original_new = Image.new

    def check_size(size):
        assert 1 <= size[0] <= 3840 and 1 <= size[1] <= 2160, size

    def resize(image, size, *args, **kwargs):
        check_size(size)
        box = kwargs.get("box")
        source_rows = image.height if box is None else math.ceil(box[3] - box[1])
        # Pillow's horizontal pass uses the new width and the source rows.
        assert size[0] * source_rows <= 3840 * 2160
        return original_resize(image, size, *args, **kwargs)

    def crop_box(image, box=None):
        if box is not None:
            check_size((box[2] - box[0], box[3] - box[1]))
        return original_crop(image, box)

    def new(mode, size, *args, **kwargs):
        check_size(size)
        return original_new(mode, size, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "resize", resize)
    monkeypatch.setattr(Image.Image, "crop", crop_box)
    monkeypatch.setattr(Image, "new", new)

    with crop.render(image, placement) as rendered:
        assert rendered.size == (3840, 2160)
        assert rendered.getpixel((1919, 1079)) == (200, 40, 40)
        if placement.kind == "letterbox":
            assert rendered.getpixel((0, 0)) == (0, 0, 0)
        if placement.kind == "blur":
            assert rendered.getpixel((0, 0)) == pytest.approx((130, 26, 26), abs=1)


def test_jpeg_bytes_round_trip():
    data = crop.to_jpeg(_image(3840, 2160))
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "JPEG" and im.size == (3840, 2160)


def test_to_jpeg_strips_source_metadata():
    image = _image(64, 36)
    image.info["comment"] = b"private caption"
    image.info["exif"] = b"Exif\0\0private"
    image.info["icc_profile"] = b"private profile"
    with Image.open(io.BytesIO(crop.to_jpeg(image))) as exported:
        assert not {"comment", "exif", "icc_profile"}.intersection(exported.info)
    assert image.info["comment"] == b"private caption"


def test_to_jpeg_is_baseline_420():
    data = crop.to_jpeg(_image(64, 36))
    assert b"\xff\xc0" in data, "expected baseline SOF0 marker"
    assert b"\xff\xc2" not in data, "progressive SOF2 marker must not be present"
    idx = data.index(b"\xff\xc0")
    n_components = data[idx + 9]
    assert n_components == 3
    sampling = [data[idx + 10 + 3 * i + 1] for i in range(n_components)]
    assert sampling == [0x22, 0x11, 0x11], "expected 4:2:0 sampling factors"


# -- keep_whole (2.0.4, live sample decision 2026-12-03) -------------------------

FULL = [0.0, 0.0, 1.0, 1.0]


def test_box_too_big_crops_centred_unless_keep_whole():
    # Textures, patterns, scenes: the AI's box is the whole image; crop anyway.
    texture = {"box": FULL, "source": "ai"}
    result = place(3000, 2160, texture, "smart")
    h = (3000 * 9 / 16) / 2160
    assert result.kind == "crop"
    assert _close(result.window, (0.0, (1 - h) / 2, 1.0, (1 + h) / 2))
    # A full-height box off-centre on x is irrelevant on a narrow image: y centre.
    stocking = {"box": [0.3, 0.0, 0.6, 1.0], "source": "ai", "keep_whole": False}
    assert place(3000, 2160, stocking, "smart").kind == "crop"
    # A wide image, box too wide and right of centre: window centred on the box.
    wide = {"box": [0.3, 0.1, 1.0, 0.9], "source": "ai"}
    w = (1500 * 16 / 9) / 4000
    assert _close(place(4000, 1500, wide, "smart").window, (0.65 - w / 2, 0.0, 0.65 + w / 2, 1.0))
    # 2.1.3: an artwork (keep_whole) is cropped the same way under Smart.
    art = {"box": FULL, "source": "ai", "keep_whole": True}
    assert place(3000, 2160, art, "smart") == result
    fits = {"box": [0.317, 0.0, 0.692, 0.706], "source": "ai", "keep_whole": True}
    assert place(3000, 2160, fits, "smart") == place(3000, 2160, {**fits, "keep_whole": False}, "smart")
    assert place(3000, 2160, fits, "smart").kind == "crop"


def test_keep_whole_leaves_the_other_rules_alone():
    marker = {"source": "ai", "none": True, "model": "m", "at": "t"}
    assert place(3000, 2160, marker, "smart").kind == "crop"  # 22% trim, no box: 2.1.3 crops
    assert place(3500, 2160, marker, "smart").kind == "crop"  # 8.8% trim
    manual = {"source": "manual", "crop": [0, 0.5, 1, 1.4], "box": FULL, "keep_whole": True}
    assert place(3000, 2160, manual, "smart").kind == "crop"
    whole = {"source": "manual", "fit": "blur", "box": FULL, "keep_whole": False}
    assert place(3000, 2160, whole, "smart") == Placement("blur", None)
    assert place(3000, 2160, {"box": FULL, "source": "ai", "keep_whole": True}, "fit").kind == "letterbox"


def test_keep_whole_no_longer_changes_the_fingerprint():
    texture = place(3000, 2160, {"box": FULL, "source": "ai"}, "smart")
    art = place(3000, 2160, {"box": FULL, "source": "ai", "keep_whole": True}, "smart")
    assert crop.fingerprint(texture, "smart") == crop.fingerprint(art, "smart")


def test_keep_whole_parsing_and_conversion():
    assert crop.focus_from_ai([0, 0, 1000, 1000], "facade", "m", "t", keep_whole=True)["keep_whole"] is True
    assert crop.focus_from_ai([0, 0, 1000, 1000], "facade", "m", "t")["keep_whole"] is False
    # Not a bool: false, never a rejection.
    assert crop.focus_from_ai([0, 0, 1000, 1000], "x", "m", "t", keep_whole="yes")["keep_whole"] is False
    stored = {"box": FULL, "source": "ai", "keep_whole": True}
    assert crop.parse_focus(json.dumps(stored)) == stored
    odd = crop.parse_focus(json.dumps({"box": FULL, "source": "ai", "keep_whole": "true"}))
    assert odd == {"box": FULL, "source": "ai"}  # a non-bool value is dropped
    # Manual choices and Reset keep the AI's keep_whole.
    manual = crop.manual_focus(stored, window=[0, 0.1, 1, 0.9], at="t2")
    assert manual["keep_whole"] is True
    assert crop.reset_focus(manual)["keep_whole"] is True


def test_an_artwork_is_framed_by_its_box_under_smart():
    """2.1.3: keep_whole artworks get Smart's best 16:9 crop, not blurred sides."""
    small_box = {"box": [0.4, 0.4, 0.6, 0.6], "source": "ai", "keep_whole": True}
    # The Hubert Robert case (3840x1659): the window centres on the box.
    result = place(3840, 1659, small_box, "smart")
    w = (1659 * 16 / 9) / 3840
    assert result.kind == "crop"
    assert _close(result.window, (0.5 - w / 2, 0.0, 0.5 + w / 2, 1.0))
    assert place(3820, 2160, small_box, "smart") == Placement("resize", None)  # within 1%
    # Fit Blurred shows it whole; Crop and Fit keep their behaviour.
    assert place(3840, 1659, small_box, "blur") == Placement("blur", None)
    assert place(3840, 1659, small_box, "crop").kind == "crop"
    assert place(3840, 1659, small_box, "fit").kind == "letterbox"
