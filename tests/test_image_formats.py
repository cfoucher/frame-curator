"""2.1.2: every library image format works end to end, with real Pillow files.

The library accepts PNG and WebP (and, since 2.1.2, GIF, BMP and AVIF when
Pillow can open it), but the share API served only .jpg/.jpeg. A client
library therefore could not download a PNG original. Each format is checked
from the inbox scan through the share API, the client cache, the thumbnail,
the TV preview, the AI payload and the TV upload (always JPEG).
"""

from __future__ import annotations

import hashlib
import io
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from homeassistant.setup import async_setup_component
from PIL import Image, UnidentifiedImageError

from custom_components.frame_curator import (
    curator,
    file_access,
    index,
    media_source,
    share_api,
)
from custom_components.frame_curator import (
    image as image_platform,
)
from custom_components.frame_curator.ai import detect_image_mime, downscale_for_focus
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.library_db import ensure_revision_schema
from custom_components.frame_curator.share_api import (
    SHARE_CONTEXT_KEY,
    ShareContext,
    register_share_views,
)
from custom_components.frame_curator.share_auth import new_key
from custom_components.frame_curator.share_client import ShareClient
from custom_components.frame_curator.thumbs import render_previews


def _pillow_writes(fmt: str) -> bool:
    try:
        Image.new("RGB", (8, 8)).save(io.BytesIO(), fmt)
    except Exception:  # noqa: BLE001 - KeyError/OSError for a missing codec
        return False
    return True


AVIF = _pillow_writes("AVIF")
needs_avif = pytest.mark.skipif(not AVIF, reason="this Pillow has no AVIF codec")

# (suffix, Pillow format, served Content-Type)
FORMATS = [
    pytest.param(".png", "PNG", "image/png", id="png"),
    pytest.param(".webp", "WEBP", "image/webp", id="webp"),
    pytest.param(".gif", "GIF", "image/gif", id="gif"),
    pytest.param(".bmp", "BMP", "image/bmp", id="bmp"),
    pytest.param(".avif", "AVIF", "image/avif", id="avif", marks=needs_avif),
]


def _image_bytes(fmt: str, size=(160, 90)) -> bytes:
    """A real image: a red/blue split, so a decode that drops data shows."""
    image = Image.new("RGB", size, (200, 30, 30))
    image.paste((30, 30, 200), (size[0] // 2, 0, size[0], size[1]))
    if fmt == "GIF":
        image = image.convert("P")
    out = io.BytesIO()
    image.save(out, fmt)
    return out.getvalue()


def _is_jpeg(data: bytes) -> bool:
    return data.startswith(b"\xff\xd8\xff")


@pytest.fixture(scope="module")
def over_limit_png():
    """A 42 MP PNG with a small compressed footprint."""
    with io.BytesIO() as buffer:
        Image.new("1", (7000, 6000)).save(buffer, "PNG")
        return buffer.getvalue()


@pytest.mark.parametrize("kind", ["over-limit", "unsupported"])
@pytest.mark.parametrize("renderer", ["thumbnail", "preview", "focus", "upload"])
async def test_renderers_reject_unsafe_input(hass, tmp_path, over_limit_png, caplog, kind, renderer):
    data = over_limit_png if kind == "over-limit" else _image_bytes("TIFF")
    rejection = ValueError if kind == "over-limit" else UnidentifiedImageError
    if renderer == "thumbnail":
        original = tmp_path / "camera.jpg"
        original.write_bytes(data)
        previews = tmp_path / "previews"
        caplog.set_level("DEBUG", logger="custom_components.frame_curator.thumbs")
        assert not render_previews(original, previews, "camera.jpg")
        assert not [path for path in previews.rglob("*") if path.is_file()]
        assert "camera.jpg" in caplog.text
    elif renderer == "preview":
        assert image_platform._shrink_jpeg(data) == data
    elif renderer == "focus":
        with pytest.raises(rejection):
            downscale_for_focus(data)
    else:
        client = SamsungFrameClient(hass, "frame.local")
        with pytest.raises(rejection):
            await client.async_preprocess_image(data)


# -- one shared set of library suffixes ----------------------------------------


def test_one_shared_suffix_set_with_the_formats_pillow_opens():
    suffixes = file_access.LIBRARY_IMAGE_SUFFIXES
    assert {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"} <= suffixes
    assert (".avif" in suffixes) is AVIF, "AVIF only when this Pillow opens it"
    # Not end to end: browsers do not show TIFF in the card's popup; HEIC
    # needs pillow-heif.
    assert not suffixes & {".tif", ".tiff", ".heic", ".heif"}
    # Shared, not copied: the share API and the curator use the same object.
    assert share_api.LIBRARY_IMAGE_SUFFIXES is suffixes
    assert curator.LIBRARY_IMAGE_SUFFIXES is suffixes


@pytest.mark.parametrize(("suffix", "fmt", "mime"), FORMATS)
def test_is_library_image_and_content_type(suffix, fmt, mime):
    assert file_access.is_library_image(f"Art{suffix.upper()}")
    assert file_access.image_content_type(f"/media/a{suffix}") == mime
    assert index.content_type_for(f"a{suffix}") == mime
    assert media_source._media_type(f"a{suffix}") == mime
    assert not file_access.is_library_image("a.tiff")
    assert not file_access.is_library_image("a.txt")


@pytest.mark.parametrize(("suffix", "fmt", "mime"), FORMATS)
def test_the_inbox_and_library_scans_pick_the_format_up(tmp_path, suffix, fmt, mime):
    (tmp_path / f"art{suffix}").write_bytes(_image_bytes(fmt))
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "scan.tiff").write_bytes(_image_bytes("TIFF"))
    assert [p.name for p in curator.library_image_files(tmp_path)] == [f"art{suffix}"]


# -- the share API ---------------------------------------------------------------

KEY, CLIENT_KEY = new_key("household")

_DDL = """
    CREATE TABLE IF NOT EXISTS local_art (
        file_path TEXT PRIMARY KEY, tags TEXT, description TEXT,
        processed_at TIMESTAMP, width INTEGER, height INTEGER,
        file_size INTEGER, is_favorite INTEGER DEFAULT 0
    )
"""


@pytest.fixture
async def shared(hass, tmp_path):
    """A primary sharing one real file per format."""
    assert await async_setup_component(hass, "http", {})
    register_share_views(hass)
    library_dir = tmp_path / "library"
    thumbs_dir = tmp_path / "thumbs"
    library_dir.mkdir()
    thumbs_dir.mkdir()
    files: dict[str, bytes] = {}
    for param in FORMATS:
        suffix, fmt, _mime = param.values
        if any(mark.name == "skipif" and mark.args and mark.args[0] for mark in param.marks):
            continue
        name = f"cottage-gardens{suffix}"
        files[name] = _image_bytes(fmt)
        (library_dir / name).write_bytes(files[name])
    db_path = tmp_path / "art_library.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(_DDL)
        ensure_revision_schema(conn)
        for name in files:
            conn.execute("INSERT INTO local_art (file_path, tags) VALUES (?, 'garden')", (f"{library_dir}/{name}",))
        conn.commit()
    hass.data.setdefault(DOMAIN, {})[SHARE_CONTEXT_KEY] = ShareContext(
        db_path=str(db_path), library_dir=str(library_dir), thumbs_dir=str(thumbs_dir), keys=[CLIENT_KEY]
    )
    return files


def _auth():
    return {"Authorization": f"Bearer {KEY}"}


@pytest.mark.parametrize(("suffix", "fmt", "mime"), FORMATS)
async def test_the_share_api_serves_the_original_with_its_content_type(
    shared, hass_client_no_auth, suffix, fmt, mime
):
    client = await hass_client_no_auth()
    name = f"cottage-gardens{suffix}"
    resp = await client.get(f"{share_api.URL_PREFIX}/image/{name}", headers=_auth())
    assert resp.status == 200
    assert resp.headers["Content-Type"] == mime
    assert await resp.read() == shared[name]
    assert resp.headers["ETag"] == f'"{hashlib.sha256(shared[name]).hexdigest()}"'


@pytest.mark.parametrize(("suffix", "fmt", "mime"), FORMATS)
async def test_the_share_thumb_is_an_avif_rendered_from_the_format(
    shared, hass_client_no_auth, suffix, fmt, mime
):
    client = await hass_client_no_auth()
    for query in ("", "?width=960"):
        resp = await client.get(f"{share_api.URL_PREFIX}/thumb/cottage-gardens{suffix}{query}", headers=_auth())
        assert resp.status == 200
        assert resp.headers["Content-Type"] == "image/avif", "an AVIF preview, whatever the name"
        with Image.open(io.BytesIO(await resp.read())) as thumb:
            # A small photo is never enlarged.
            assert (thumb.format, thumb.size) == ("AVIF", (160, 90))


@pytest.mark.parametrize(("suffix", "fmt", "mime"), FORMATS)
async def test_a_client_fetches_and_caches_the_format_under_its_name(
    shared, hass_client_no_auth, tmp_path, suffix, fmt, mime
):
    test_client = await hass_client_no_auth()
    share = ShareClient(test_client.session, str(test_client.make_url("")), KEY)
    cache = FrameCache(tmp_path / "frameart_cache")
    name = f"cottage-gardens{suffix}"
    data = shared[name]
    await cache.fetch(share, name, len(data), hashlib.sha256(data).hexdigest())
    cached = cache.path(name)
    assert cached.name == name, "the extension is kept"
    assert cached.read_bytes() == data
    thumb = await cache.thumb(share, name)
    with Image.open(thumb) as image:
        assert image.format == "AVIF"


# -- preview, AI payload and the TV upload ------------------------------------------


@pytest.mark.parametrize(("suffix", "fmt", "mime"), FORMATS)
def test_the_tv_preview_is_a_jpeg(suffix, fmt, mime):
    assert _is_jpeg(image_platform._shrink_jpeg(_image_bytes(fmt)))


@pytest.mark.parametrize(("suffix", "fmt", "mime"), FORMATS)
async def test_the_tv_upload_converts_the_format_to_jpeg(hass, suffix, fmt, mime):
    client = SamsungFrameClient(hass, "frame.local", "REMOTE")
    client.set_resize_mode("crop")
    out = await client.async_preprocess_image(_image_bytes(fmt))
    assert _is_jpeg(out)
    with Image.open(io.BytesIO(out)) as image:
        assert image.size == (3840, 2160)
        left, right = image.getpixel((100, 1080)), image.getpixel((3740, 1080))
    assert left[0] > 150 and right[2] > 150, (left, right)


@pytest.mark.parametrize(("suffix", "fmt", "mime"), FORMATS)
def test_the_ai_payload_is_a_format_every_provider_reads(hass, tmp_path, suffix, fmt, mime):
    hass.config.config_dir = str(tmp_path)
    path = tmp_path / f"art{suffix}"
    data = _image_bytes(fmt)
    path.write_bytes(data)
    image = curator._read_library_image(hass, Path(path))
    assert detect_image_mime(curator._ai_payload(image.original, curator._analyzer_limits(None))) == "image/jpeg"
    assert (image.width, image.height) == (160, 90)
    assert image.file_size == len(data), "the library keeps the original's size"
    assert image.original == data
