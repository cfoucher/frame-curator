"""Smart crop: where a library image sits on the Frame's 16:9 screen.

Pure functions, unit-tested. ``focus`` is the ``local_art.focus`` JSON (see
``parse_focus``): an AI subject box and/or a manual choice, as fractions of
the image. ``place`` turns image size + focus + the frame's fit mode into a
``Placement``; ``render`` draws it at 3840x2160; ``fingerprint`` identifies
the decision so a changed crop re-uploads.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
from dataclasses import dataclass
from typing import Any

TARGET_W, TARGET_H = 3840, 2160
TARGET_RATIO = TARGET_W / TARGET_H
# Within this relative difference an image counts as 16:9 (plain resize).
RATIO_TOLERANCE = 0.01
# Blurred sides: Gaussian radius at 4K, and how dark the background gets.
BLUR_RADIUS_4K = 40
BLUR_DARKEN = 0.35

# Image fit (2.1.3, user decision 2026-12-05): Smart always fills the screen
# with the best 16:9 crop and never blurs on its own; Center Crop and Fit
# Black are unchanged; Fit Blurred shows every non-16:9 image whole with
# blurred, darkened sides. keep_whole is stored but no mode uses it.
MODE_SMART = "smart"
MODE_CROP = "crop"
MODE_FIT = "fit"
MODE_BLUR = "blur"
MODES = (MODE_SMART, MODE_CROP, MODE_FIT, MODE_BLUR)
SOURCE_AI = "ai"
SOURCE_MANUAL = "manual"
FIT_BLUR = "blur"


@dataclass(frozen=True)
class Placement:
    """How to fill the screen.

    ``kind``: ``resize`` (already 16:9), ``crop`` (``window`` as fractions
    x0, y0, x1, y1 of the image; None = centre crop), ``blur`` (whole image,
    blurred sides) or ``letterbox`` (whole image, black bars: the Fit mode).
    """

    kind: str
    window: tuple[float, float, float, float] | None


# -- focus --------------------------------------------------------------------


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def valid_box(box: Any) -> list[float] | None:
    """``[x0, y0, x1, y1]`` fractions with 0 <= x0 < x1 <= 1 (same for y), else None."""
    if not isinstance(box, list | tuple) or len(box) != 4:
        return None
    values = [_number(item) for item in box]
    if any(item is None for item in values):
        return None
    x0, y0, x1, y1 = values
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        return None
    return [x0, y0, x1, y1]


def no_box_marker(model: str, at: str) -> dict:
    """Stored when the AI gave no usable box: placement treats it as no focus."""
    return {"source": SOURCE_AI, "none": True, "model": model, "at": at}


def focus_from_ai(
    box_2d: Any, subject: Any, model: str, at: str, keep_whole: Any = False
) -> dict | None:
    """Convert a Gemini ``[ymin, xmin, ymax, xmax]`` (0-1000) box, or None."""
    if not isinstance(box_2d, list | tuple) or len(box_2d) != 4:
        return None
    values = [_number(item) for item in box_2d]
    if any(item is None or not 0 <= item <= 1000 for item in values):
        return None
    ymin, xmin, ymax, xmax = (item / 1000 for item in values)
    box = valid_box([round(xmin, 4), round(ymin, 4), round(xmax, 4), round(ymax, 4)])
    if box is None:
        return None
    return {
        "box": box,
        "source": SOURCE_AI,
        "subject": str(subject)[:200] if isinstance(subject, str) else "",
        # Only a real boolean true counts; anything else is false.
        "keep_whole": keep_whole is True,
        "model": model,
        "at": at,
    }


def parse_focus(raw: Any) -> dict | None:
    """The stored focus as a dict, or None when absent or invalid."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    source = raw.get("source")
    if source not in (SOURCE_AI, SOURCE_MANUAL):
        return None
    result: dict[str, Any] = {}
    if raw.get("none") is True:
        # The back-fill's "no usable box" marker (AI only, never with a box):
        # placement treats it like no focus; the back-fill does not resend it.
        if source != SOURCE_AI or any(key in raw for key in ("box", "crop", "fit")):
            return None
        result["none"] = True
    if "box" in raw:
        box = valid_box(raw["box"])
        if box is None:
            return None
        result["box"] = box
    if "crop" in raw:
        window = valid_box(raw["crop"])
        if window is None or source != SOURCE_MANUAL:
            return None
        result["crop"] = window
    if "fit" in raw:
        if raw["fit"] != FIT_BLUR or source != SOURCE_MANUAL:
            return None
        result["fit"] = FIT_BLUR
    if not result:
        return None
    for key in ("subject", "model", "at"):
        if isinstance(raw.get(key), str):
            result[key] = raw[key]
    if isinstance(raw.get("keep_whole"), bool):
        result["keep_whole"] = raw["keep_whole"]
    result["source"] = source
    return {key: result[key] for key in raw if key in result}


def dump_focus(focus: dict | None) -> str | None:
    return None if focus is None else json.dumps(focus, separators=(",", ":"))


def manual_focus(
    existing: dict | None, *, window: Any = None, whole: bool = False, at: str
) -> dict:
    """A manual choice that keeps the AI box (and its subject) for Reset."""
    base = {
        key: existing[key]
        for key in ("box", "subject", "model", "keep_whole")
        if existing and key in existing
    }
    if whole:
        return {**base, "source": SOURCE_MANUAL, "fit": FIT_BLUR, "at": at}
    crop_window = valid_box(window)
    if crop_window is None:
        raise ValueError("crop must be [x0, y0, x1, y1] fractions with x0 < x1 and y0 < y1")
    return {**base, "source": SOURCE_MANUAL, "crop": crop_window, "at": at}


def reset_focus(existing: dict | None) -> dict | None:
    """Drop a manual choice; the AI box stays (None when there is none)."""
    if not existing or "box" not in existing:
        return None
    return {
        key: existing[key]
        for key in ("box", "subject", "model", "keep_whole")
        if key in existing
    } | {"source": SOURCE_AI}


# -- placement ----------------------------------------------------------------


def _ratio_matches(width: int, height: int) -> bool:
    return abs((width / height) / TARGET_RATIO - 1) <= RATIO_TOLERANCE


def _window(width: int, height: int, centre: float) -> tuple[float, float, float, float]:
    """The largest 16:9 window on the trimmed axis, centred at ``centre``, clamped."""
    if width / height > TARGET_RATIO:
        size = (height * TARGET_RATIO) / width
        start = min(max(centre - size / 2, 0.0), 1.0 - size)
        return (start, 0.0, start + size, 1.0)
    size = (width / TARGET_RATIO) / height
    start = min(max(centre - size / 2, 0.0), 1.0 - size)
    return (0.0, start, 1.0, start + size)


def _trims_x(width: int, height: int) -> bool:
    return width / height > TARGET_RATIO


def place(width: Any, height: Any, focus: dict | None, mode: str) -> Placement:
    """Decide how the image fills the screen; see the smart-crop spec (2.1.3).

    Smart: a manual Show whole (blurred sides), else a manual crop window,
    else a plain resize within 1% of 16:9, else the largest 16:9 window
    centred on the AI's box (even a box larger than the window), else a
    centre crop. Smart never blurs on its own. ``keep_whole`` is ignored.
    """
    if mode == MODE_FIT:
        return Placement("letterbox", None)
    sized = isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0
    if mode == MODE_BLUR:
        # Fit Blurred: every image that is not 16:9 is shown whole.
        if sized and _ratio_matches(width, height):
            return Placement("resize", None)
        return Placement("blur", None)
    if not sized:
        # Unknown size (old rows): the renderer centre-crops from the pixels.
        return Placement("crop", None)
    if mode != MODE_SMART:
        return Placement("crop", _window(width, height, 0.5))
    if focus and focus.get("source") == SOURCE_MANUAL:
        if focus.get("fit") == FIT_BLUR:
            return Placement("blur", None)
        if "crop" in focus:
            x0, y0, x1, y1 = focus["crop"]
            centre = (x0 + x1) / 2 if _trims_x(width, height) else (y0 + y1) / 2
            if _ratio_matches(width, height):
                return Placement("resize", None)
            return Placement("crop", _window(width, height, centre))
    if _ratio_matches(width, height):
        return Placement("resize", None)
    box = focus.get("box") if focus else None
    if box:
        # The largest 16:9 window centred on the box, clamped. A box too big
        # for it (artworks, textures, scenes) is trimmed, which is accepted:
        # Smart always fills the screen (2.1.3).
        x0, y0, x1, y1 = box
        centre = (x0 + x1) / 2 if _trims_x(width, height) else (y0 + y1) / 2
        return Placement("crop", _window(width, height, centre))
    # No focus (or the back-fill's "no box" marker): a centre crop, whatever
    # the trim (2.1.3 removed the 2.0.4 rule that blurred big trims).
    return Placement("crop", _window(width, height, 0.5))


def legacy_current(
    placement: Placement | None,
    mode: str | None = None,
    width: Any = None,
    height: Any = None,
) -> bool:
    """Whether an upload made before 2.0.4 (no fingerprint) has today's pixels.

    Before 2.0.4 a frame either centre-cropped (Crop) or letterboxed (Fit).
    True when today's decision draws the same: a plain resize, an unknown
    size, a letterbox in Fit, or the centre window in Smart or Crop.
    """
    if placement is None or placement.kind == "resize":
        return True
    if placement.kind == "letterbox":
        return mode == MODE_FIT
    if placement.kind != "crop" or mode not in (MODE_SMART, MODE_CROP):
        return False
    if placement.window is None:
        return True
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        return False
    centre = _window(width, height, 0.5)
    return all(abs(a - b) <= 1e-6 for a, b in zip(placement.window, centre, strict=True))


def fingerprint(placement: Placement, mode: str) -> str:
    """A short stable id of the decision; a different one means re-upload."""
    window = None if placement.window is None else [round(v, 4) for v in placement.window]
    payload = json.dumps([mode, placement.kind, window], separators=(",", ":"))
    return hashlib.sha1(payload.encode(), usedforsecurity=False).hexdigest()[:16]


def as_payload(placement: Placement) -> dict:
    """The decision for the card: kind and window fractions."""
    window = None if placement.window is None else [round(v, 4) for v in placement.window]
    return {"kind": placement.kind, "window": window}


# -- rendering (blocking; run in the executor) --------------------------------


def _fill(image, width: int, height: int):
    """Scale to fill ``width`` x ``height`` and centre-crop (the old Crop mode)."""
    from PIL import Image

    ratio = image.width / image.height
    if ratio > width / height:
        new_w, new_h = max(width, round(image.width * height / image.height)), height
    else:
        new_w, new_h = width, max(height, round(image.height * width / image.width))
    resized = image.resize((new_w, new_h), Image.LANCZOS)
    left = (new_w - width) // 2
    top = (new_h - height) // 2
    return resized.crop((left, top, left + width, top + height))


def _fit_size(image) -> tuple[int, int]:
    if image.width / image.height > TARGET_RATIO:
        return TARGET_W, max(1, round(TARGET_W * image.height / image.width))
    return max(1, round(TARGET_H * image.width / image.height)), TARGET_H


def render(image, placement: Placement):
    """Blocking: draw ``placement`` at 3840x2160 (RGB)."""
    from PIL import Image, ImageEnhance, ImageFilter

    image = image.convert("RGB")
    if placement.kind == "resize":
        return image.resize((TARGET_W, TARGET_H), Image.LANCZOS)
    if placement.kind == "crop":
        if placement.window is None:
            return _fill(image, TARGET_W, TARGET_H)
        x0, y0, x1, y1 = placement.window
        box = (
            round(x0 * image.width),
            round(y0 * image.height),
            max(round(x1 * image.width), round(x0 * image.width) + 1),
            max(round(y1 * image.height), round(y0 * image.height) + 1),
        )
        return image.crop(box).resize((TARGET_W, TARGET_H), Image.LANCZOS)
    new_w, new_h = _fit_size(image)
    fitted = image.resize((new_w, new_h), Image.LANCZOS)
    if placement.kind == "letterbox":
        canvas = Image.new("RGB", (TARGET_W, TARGET_H), (0, 0, 0))
    else:
        # Blur a quarter-size copy (the same look as radius 40 at 4K, far
        # cheaper), darken it, and scale it back up.
        scale = 4
        small = _fill(image, TARGET_W // scale, TARGET_H // scale)
        small = small.filter(ImageFilter.GaussianBlur(BLUR_RADIUS_4K / scale))
        small = ImageEnhance.Brightness(small).enhance(1.0 - BLUR_DARKEN)
        canvas = small.resize((TARGET_W, TARGET_H), Image.BILINEAR)
    canvas.paste(fitted, ((TARGET_W - new_w) // 2, (TARGET_H - new_h) // 2))
    return canvas


def to_jpeg(image) -> bytes:
    out = io.BytesIO()
    image.save(
        out,
        format="JPEG",
        comment=b"",  # Pillow otherwise inherits the source JPEG comment.
        quality=92,
        optimize=True,
        progressive=False,
        subsampling=2,
    )
    return out.getvalue()
