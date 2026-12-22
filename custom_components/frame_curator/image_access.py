"""Bounds for opening library image formats with Pillow."""

from PIL import ExifTags, Image

from .file_access import LIBRARY_PILLOW_FORMATS

MAX_RENDER_IMAGE_PIXELS = 40_000_000
MAX_LIBRARY_IMAGE_PIXELS = 150_000_000


class UnsafeImageError(ValueError):
    """The image exceeds the configured safety limits."""


def open_image(
    source,
    *,
    max_pixels: int = MAX_LIBRARY_IMAGE_PIXELS,
    render_size: tuple[int, int] | None = None,
) -> Image.Image:
    """Check the header and reduce JPEG decode size when requested."""
    try:
        image = Image.open(source, formats=LIBRARY_PILLOW_FORMATS)
    except Image.DecompressionBombError as err:
        raise UnsafeImageError("Image dimensions exceed Pillow's safety limit") from err
    jpeg = image.format == "JPEG"
    header_limit = min(max_pixels, MAX_LIBRARY_IMAGE_PIXELS if jpeg else MAX_RENDER_IMAGE_PIXELS)
    try:
        _check_pixels(image, header_limit)
        if render_size is not None and jpeg and (image.width > render_size[0] or image.height > render_size[1]):
            if image.width * image.height > MAX_RENDER_IMAGE_PIXELS:
                # JPEG draft works in powers of two. A half-size decode
                # suffices even for a JPEG at the library's header limit.
                render_size = (
                    min(render_size[0], max(1, image.width // 2)),
                    min(render_size[1], max(1, image.height // 2)),
                )
            image.draft("RGB", render_size)
            _check_pixels(image, MAX_RENDER_IMAGE_PIXELS)
    except BaseException:
        image.close()
        raise
    return image


def _check_pixels(image: Image.Image, limit: int) -> None:
    if image.width <= 0 or image.height <= 0 or image.width * image.height > limit:
        raise UnsafeImageError(f"Image dimensions exceed the {limit:,}-pixel limit")


def display_dimensions(image: Image.Image) -> tuple[int, int]:
    """Read oriented dimensions from the header without decoding pixels."""
    # Pillow's PNG getexif() decodes the image if its header has no EXIF.
    if image.format == "PNG" and "exif" not in image.info:
        return image.size
    if image.getexif().get(ExifTags.Base.Orientation) in (5, 6, 7, 8):
        return image.height, image.width
    return image.size
