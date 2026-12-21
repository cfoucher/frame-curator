"""Bounds for opening library image formats with Pillow."""

from PIL import Image

from .file_access import LIBRARY_PILLOW_FORMATS

MAX_RENDER_IMAGE_PIXELS = 40_000_000


class UnsafeImageError(ValueError):
    """The image exceeds the configured safety limits."""


def open_image(source, *, max_pixels: int = MAX_RENDER_IMAGE_PIXELS) -> Image.Image:
    """Open a supported image and check its dimensions before decoding."""
    try:
        image = Image.open(source, formats=LIBRARY_PILLOW_FORMATS)
    except Image.DecompressionBombError as err:
        raise UnsafeImageError("Image dimensions exceed Pillow's safety limit") from err
    if image.width <= 0 or image.height <= 0 or image.width * image.height > max_pixels:
        image.close()
        raise UnsafeImageError(f"Image dimensions exceed the {max_pixels:,}-pixel limit")
    return image
