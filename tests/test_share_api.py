"""Behaviour tests for the share API served by the library primary."""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp.test_utils import make_mocked_request
from awesomeversion import AwesomeVersion
from homeassistant.setup import async_setup_component
from PIL import Image

from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.library_db import (
    changes_since,
    ensure_revision_schema,
)
from custom_components.frame_curator.share_api import (
    SHARE_CONTEXT_KEY,
    ShareContext,
    ShareImageView,
    ShareLibraryView,
    ShareThumbView,
    get_share_context,
    register_share_views,
)
from custom_components.frame_curator.share_auth import new_key
from custom_components.frame_curator.share_client import ShareClient
from tests import test_primary_writer as primary_tests

enrolled_fixture = primary_tests.enrolled_fixture
enrolled_service = primary_tests.enrolled_service

PREFIX = "/api/frame_curator/share/"
KEY, CLIENT_KEY = new_key("household")
OTHER_KEY, OTHER_CLIENT_KEY = new_key("other")

_LOCAL_ART_DDL = """
    CREATE TABLE IF NOT EXISTS local_art (
        file_path TEXT PRIMARY KEY,
        tags TEXT,
        description TEXT,
        processed_at TIMESTAMP,
        width INTEGER,
        height INTEGER,
        file_size INTEGER,
        is_favorite INTEGER DEFAULT 0
    )
"""

A_SHA = "a" * 64
A_BYTES = b"\xff\xd8\xff\xe0 image a"
B_BYTES = b"\xff\xd8\xff\xe0 image b"
THUMB_BYTES = b"small preview of a"
LARGE_BYTES = b"large preview of a"


def _build_library(tmp_path):
    library_dir = tmp_path / "library"
    thumbs_dir = tmp_path / "thumbs"
    library_dir.mkdir()
    thumbs_dir.mkdir()
    (library_dir / "a.jpg").write_bytes(A_BYTES)
    (library_dir / "b.JPEG").write_bytes(B_BYTES)
    (library_dir / "a.png").write_bytes(b"png")
    (library_dir / "gone.jpg").write_bytes(b"not in db")
    for edge, data in (("420", THUMB_BYTES), ("960", LARGE_BYTES)):
        (thumbs_dir / edge).mkdir()
        (thumbs_dir / edge / "a.jpg.avif").write_bytes(data)
    (tmp_path / "secrets.yaml").write_text("secret: 1")
    db_path = tmp_path / "art_library.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(_LOCAL_ART_DDL)
        ensure_revision_schema(conn)
        for name, sha in (("a.jpg", A_SHA), ("b.JPEG", None), ("a.png", None)):
            conn.execute(
                "INSERT INTO local_art (file_path, tags, width, height) "
                "VALUES (?, 'tag', 10, 20)",
                (f"{library_dir}/{name}",),
            )
            if sha:
                conn.execute(
                    "UPDATE local_art SET sha256 = ? WHERE name = ?", (sha, name)
                )
        # A row whose file is missing from disk.
        conn.execute(
            "INSERT INTO local_art (file_path, tags) VALUES (?, 'tag')",
            (f"{library_dir}/missing.jpg",),
        )
        conn.commit()
    return ShareContext(
        db_path=str(db_path),
        library_dir=str(library_dir),
        thumbs_dir=str(thumbs_dir),
        keys=[CLIENT_KEY],
    )


@pytest.fixture
async def http_ready(hass):
    assert await async_setup_component(hass, "http", {})
    register_share_views(hass)
    return hass


@pytest.fixture
async def primary_setup(http_ready, tmp_path):
    """A loaded primary: the share context is present."""
    hass = http_ready
    context = _build_library(tmp_path)
    hass.data.setdefault(DOMAIN, {})[SHARE_CONTEXT_KEY] = context
    return context


@pytest.fixture
async def client_setup(http_ready, tmp_path):
    """A client-role box: library files may exist but no share context."""
    _build_library(tmp_path)
    return None


async def get(client, path, key=None, headers=None):
    all_headers = dict(headers or {})
    if key is not None:
        all_headers["Authorization"] = f"Bearer {key}"
    return await client.get(PREFIX + path, headers=all_headers)


async def test_library_requires_key(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    assert (await client.get(PREFIX + "library")).status == 401
    assert (await get(client, "library", OTHER_KEY)).status == 401
    assert (await get(client, "image/a.jpg")).status == 401
    assert (await get(client, "thumb/a.jpg")).status == 401


async def test_refused_share_keys_log_remote_address_once_per_interval(primary_setup, hass, caplog):
    library = ShareLibraryView(hass)
    image = ShareImageView(hass)
    bad_key = "refused-share-secret"

    def request(kind, remote):
        return make_mocked_request(
            "GET", PREFIX + kind, headers={"Authorization": f"Bearer {bad_key}"}
        ).clone(remote=remote)

    with patch("custom_components.frame_curator.share_api.monotonic", create=True) as clock:
        clock.return_value = 100
        assert (await library.get(request("library", "192.0.2.11"))).status == 401
        assert (await image.get(request("image/a.jpg", "192.0.2.11"), "a.jpg")).status == 401
        assert (await library.get(request("library", "192.0.2.12"))).status == 401
        clock.return_value = 401
        assert (await library.get(request("library", "192.0.2.11"))).status == 401

    messages = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert sum("192.0.2.11" in message for message in messages) == 2
    assert sum("192.0.2.12" in message for message in messages) == 1
    assert bad_key not in caplog.text


async def test_library_full_then_304(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    first = await get(client, "library", KEY)
    assert first.status == 200
    body = await first.json()
    assert body["full"] is True
    assert body["deleted"] == []
    names = {row["name"] for row in body["rows"]}
    assert names == {"a.jpg", "b.JPEG", "a.png", "missing.jpg"}
    row_a = next(row for row in body["rows"] if row["name"] == "a.jpg")
    assert row_a["sha256"] == A_SHA
    etag = first.headers["ETag"]
    assert etag == f'"{body["epoch"]}-{body["revision"]}"'

    second = await get(client, "library", KEY, {"If-None-Match": etag})
    assert second.status == 304
    assert await second.read() == b""


async def test_library_since_returns_only_changes(
    primary_setup, hass_client_no_auth
):
    client = await hass_client_no_auth()
    body = await (await get(client, "library", KEY)).json()
    with closing(sqlite3.connect(primary_setup.db_path)) as conn:
        conn.execute("DELETE FROM local_art WHERE name = 'a.png'")
        conn.execute("UPDATE local_art SET tags = 'new' WHERE name = 'b.JPEG'")
        conn.commit()

    resp = await get(
        client,
        f"library?since={body['revision']}&epoch={body['epoch']}",
        KEY,
        {"If-None-Match": f'"{body["epoch"]}-{body["revision"]}"'},
    )
    assert resp.status == 200
    delta = await resp.json()
    assert delta["full"] is False
    assert [row["name"] for row in delta["rows"]] == ["b.JPEG"]
    assert delta["deleted"] == ["a.png"]
    assert resp.headers["ETag"] == f'"{delta["epoch"]}-{delta["revision"]}"'


async def test_library_bad_since_is_400(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    assert (await get(client, "library?since=abc", KEY)).status == 400


async def test_revoked_key_rejected_immediately(primary_setup, hass, hass_client_no_auth):
    client = await hass_client_no_auth()
    assert (await get(client, "library", KEY)).status == 200
    hass.data[DOMAIN][SHARE_CONTEXT_KEY] = replace(primary_setup, keys=[])
    assert (await get(client, "library", KEY)).status == 401


async def test_image_served_with_sha_etag(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    resp = await get(client, "image/a.jpg", KEY)
    assert resp.status == 200
    assert await resp.read() == A_BYTES
    assert resp.headers["ETag"] == f'"{A_SHA}"'
    assert resp.content_type == "image/jpeg"

    again = await get(client, "image/a.jpg", KEY, {"If-None-Match": f'"{A_SHA}"'})
    assert again.status == 304


async def test_image_uppercase_jpeg_without_sha(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    resp = await get(client, "image/b.JPEG", KEY)
    assert resp.status == 200
    assert await resp.read() == B_BYTES
    assert resp.headers.get("ETag") != f'"{A_SHA}"'


async def test_thumb_served_and_missing_thumb_404(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    resp = await get(client, "thumb/a.jpg", KEY)
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "image/avif"
    assert await resp.read() == THUMB_BYTES
    assert await (await get(client, "thumb/a.jpg?width=960", KEY)).read() == LARGE_BYTES
    assert await (await get(client, "thumb/a.jpg?width=640", KEY)).read() == THUMB_BYTES
    assert (await get(client, "thumb/b.JPEG", KEY)).status == 404


def _real_jpeg(path, size=(900, 600)):
    from PIL import Image

    Image.new("RGB", size, (10, 120, 200)).save(path, "JPEG")
    return path.read_bytes()


def _sha_of(context, name):
    with closing(sqlite3.connect(context.db_path)) as conn:
        return conn.execute(
            "SELECT sha256 FROM local_art WHERE name = ?", (name,)
        ).fetchone()[0]


async def test_thumb_etag_is_versioned_not_image_etag(
    primary_setup, hass_client_no_auth
):
    client = await hass_client_no_auth()
    resp = await get(client, "thumb/a.jpg", KEY)
    assert resp.status == 200
    etag = f'"{A_SHA}-420-avif-1"'
    assert resp.headers["ETag"] == etag
    assert resp.headers["ETag"] != f'"{A_SHA}"'
    again = await get(client, "thumb/a.jpg", KEY, {"If-None-Match": etag})
    assert again.status == 304
    stale = await get(client, "thumb/a.jpg", KEY, {"If-None-Match": f'"{A_SHA}"'})
    assert stale.status == 200
    large = await get(client, "thumb/a.jpg?width=960", KEY, {"If-None-Match": etag})
    assert large.status == 200
    assert large.headers["ETag"] == f'"{A_SHA}-960-avif-1"'


async def test_missing_thumb_rendered_on_request(
    primary_setup, hass_client_no_auth, tmp_path
):
    from PIL import Image

    image_bytes = _real_jpeg(tmp_path / "library" / "b.JPEG")
    client = await hass_client_no_auth()
    resp = await get(client, "thumb/b.JPEG", KEY)
    assert resp.status == 200
    body = await resp.read()
    with Image.open(io.BytesIO(body)) as thumb:
        assert (thumb.format, thumb.size) == ("AVIF", (420, 280))
    assert (tmp_path / "thumbs" / "420" / "b.JPEG.avif").read_bytes() == body
    assert (tmp_path / "thumbs" / "960" / "b.JPEG.avif").is_file()
    large = await (await get(client, "thumb/b.JPEG?width=960", KEY)).read()
    with Image.open(io.BytesIO(large)) as thumb:
        assert thumb.size == (900, 600)
    # sha256 is still unknown for b.JPEG: no ETag rather than a guessed one.
    assert "ETag" not in resp.headers
    assert image_bytes


async def test_both_sizes_requested_together_decode_once(primary_setup, hass_client_no_auth, tmp_path):
    from custom_components.frame_curator import thumbs

    _real_jpeg(tmp_path / "library" / "b.JPEG")
    client = await hass_client_no_auth()
    with patch.object(thumbs, "render_previews", side_effect=thumbs.render_previews) as render:
        small, large = await asyncio.gather(
            get(client, "thumb/b.JPEG", KEY), get(client, "thumb/b.JPEG?width=960", KEY)
        )
    assert (small.status, large.status) == (200, 200)
    assert render.call_count == 1


async def test_unrenderable_preview_is_an_error_not_the_original(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    for query in ("", "?width=960"):
        resp = await get(client, f"thumb/a.png{query}", KEY)
        assert resp.status == 404
        assert await resp.read() != b"png"


@pytest.mark.parametrize("case", ["420-is-library", "960-is-library", "library-is-420", "420-is-inbox"])
async def test_linked_size_folder_is_not_served(primary_setup, hass, hass_client_no_auth, tmp_path, case):
    """``a.jpg``'s preview would have the path of another original, ``a.jpg.avif``."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    previews = tmp_path / "previews"
    previews.mkdir()
    library = tmp_path / "library"
    if case == "library-is-420":
        library = library.rename(previews / "420")
    originals = inbox if case == "420-is-inbox" else library
    if case != "library-is-420":
        (previews / case[:3]).symlink_to(originals, target_is_directory=True)
    _real_jpeg(library / "a.jpg")
    (originals / "a.jpg.avif").write_bytes(b"another original")
    hass.data[DOMAIN][SHARE_CONTEXT_KEY] = replace(
        primary_setup, library_dir=str(library), thumbs_dir=str(previews), inbox_dir=str(inbox)
    )
    client = await hass_client_no_auth()
    for query in ("", "?width=960"):
        resp = await get(client, f"thumb/a.jpg{query}", KEY)
        assert resp.status == 404
        assert b"another original" not in await resp.read()
    assert (originals / "a.jpg.avif").read_bytes() == b"another original"


async def test_image_without_sha_computes_and_stores_it(
    primary_setup, hass_client_no_auth
):
    import hashlib

    assert _sha_of(primary_setup, "b.JPEG") is None
    client = await hass_client_no_auth()
    resp = await get(client, "image/b.JPEG", KEY)
    assert resp.status == 200
    digest = hashlib.sha256(B_BYTES).hexdigest()
    assert resp.headers["ETag"] == f'"{digest}"'
    assert await resp.read() == B_BYTES
    assert _sha_of(primary_setup, "b.JPEG") == digest


async def test_traversal_and_unknown_names_404(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    # Home Assistant's security filter answers encoded traversal with 400
    # before the view runs; either way nothing is served.
    for name in ["..%2Fsecrets.yaml", "%2E%2E/secrets.yaml", "..%2F..%2Fsecrets.yaml"]:
        for kind in ("image", "thumb"):
            status = (await get(client, f"{kind}/{name}", KEY)).status
            assert status in (400, 404), (kind, name, status)
    for name in ["nope.jpg", "gone.jpg", "missing.jpg", "a.txt"]:
        assert (await get(client, f"image/{name}", KEY)).status == 404, name
        assert (await get(client, f"thumb/{name}", KEY)).status == 404, name
    # 2.1.2: a PNG in the library is served (2.1.1 answered 404); its bytes
    # here are not a real image, so no thumbnail can be rendered.
    png = await get(client, "image/a.png", KEY)
    assert png.status == 200
    assert png.headers["Content-Type"] == "image/png"
    assert (await get(client, "thumb/a.png", KEY)).status == 404


async def test_symlink_out_of_library_is_404(
    primary_setup, hass_client_no_auth, tmp_path
):
    """A listed name whose file resolves outside library_dir is not served."""
    link = tmp_path / "library" / "link.jpg"
    try:
        link.symlink_to(tmp_path / "secrets.yaml")
    except OSError:
        pytest.skip("symlinks unsupported here")
    with closing(sqlite3.connect(primary_setup.db_path)) as conn:
        conn.execute(
            "INSERT INTO local_art (file_path, tags) VALUES (?, 't')", (str(link),)
        )
        conn.commit()
    client = await hass_client_no_auth()
    assert (await get(client, "image/link.jpg", KEY)).status == 404


@pytest.mark.parametrize("view_cls", [ShareImageView, ShareThumbView])
async def test_view_rejects_path_names_directly(
    primary_setup, hass, tmp_path, view_cls
):
    """The view's own name check, without HA's security filter in front.

    A DB row named like a path still cannot leave the base directory.
    """
    with closing(sqlite3.connect(primary_setup.db_path)) as conn:
        conn.execute(
            "INSERT INTO local_art (file_path, name, tags) VALUES (?, ?, 't')",
            ("/elsewhere/x.jpg", "../x.jpg"),
        )
        conn.commit()
    (tmp_path / "x.jpg").write_bytes(b"outside")
    view = view_cls(hass)
    for name in ["../x.jpg", "..", "../secrets.yaml", "library/a.jpg", ""]:
        request = make_mocked_request(
            "GET", "/", headers={"Authorization": f"Bearer {KEY}"}
        )
        resp = await view.get(request, name)
        assert resp.status == 404, name


async def test_ha_token_is_not_accepted(
    primary_setup, hass_client_no_auth, hass_access_token
):
    client = await hass_client_no_auth()
    assert (await get(client, "library", hass_access_token)).status == 401
    assert (await get(client, "image/a.jpg", hass_access_token)).status == 401


async def test_client_role_serves_nothing(client_setup, hass, hass_client_no_auth):
    assert get_share_context(hass) is None
    client = await hass_client_no_auth()
    assert (await get(client, "library", KEY)).status == 404
    assert (await get(client, "image/a.jpg", KEY)).status == 404
    assert (await get(client, "thumb/a.jpg", KEY)).status == 404


async def test_share_thumb_waits_on_loop_and_503s(
    primary_setup, hass, hass_client_no_auth, tmp_path, monkeypatch
):
    """A render waits for a slot on the loop (not in a thread); no slot in time is 503."""
    from custom_components.frame_curator import share_api

    _real_jpeg(tmp_path / "library" / "b.JPEG")
    monkeypatch.setattr(share_api, "RENDER_WAIT_SECONDS", 0.05)
    executor_jobs = []
    real_add = hass.async_add_executor_job

    def spy(target, *args):
        executor_jobs.append(getattr(target, "__name__", repr(target)))
        return real_add(target, *args)

    monkeypatch.setattr(hass, "async_add_executor_job", spy)
    client = await hass_client_no_auth()
    slots = share_api._loop_render_slots()
    await slots.acquire()
    await slots.acquire()
    try:
        busy = await get(client, "thumb/b.JPEG", KEY)
        assert busy.status == 503
        assert busy.headers["Retry-After"] == "5"
        assert "ensure_thumb" not in executor_jobs
        assert not (tmp_path / "thumbs" / "420" / "b.JPEG.avif").exists()
        # A thumbnail already on disk needs no slot.
        assert (await get(client, "thumb/a.jpg", KEY)).status == 200
    finally:
        slots.release()
        slots.release()
    ok = await get(client, "thumb/b.JPEG", KEY)
    assert ok.status == 200
    assert "ensure_thumb" in executor_jobs
    assert (tmp_path / "thumbs" / "420" / "b.JPEG.avif").is_file()


@pytest.mark.parametrize("kind", ["image", "thumb"])
async def test_precompressed_sibling_not_served(
    primary_setup, hass_client_no_auth, tmp_path, kind
):
    """``<name>.gz``/``.br`` beside a file is never served, whatever Accept-Encoding says."""
    served = tmp_path / ("library/a.jpg" if kind == "image" else "thumbs/420/a.jpg.avif")
    for suffix in (".gz", ".br"):
        served.with_name(served.name + suffix).write_bytes(b"precompressed sibling")
    expected = A_BYTES if kind == "image" else THUMB_BYTES
    client = await hass_client_no_auth()
    resp = await get(client, f"{kind}/a.jpg", KEY, {"Accept-Encoding": "gzip, br"})
    assert resp.status == 200
    assert "Content-Encoding" not in resp.headers
    assert await resp.read() == expected


async def test_malformed_key_skipped(primary_setup, hass, hass_client_no_auth, caplog):
    """A malformed stored key is dropped at load with one warning; requests get 401."""
    from custom_components.frame_curator.share_auth import (
        keys_from_options,
        keys_to_options,
    )

    stored = keys_to_options([CLIENT_KEY]) + [
        {"key_id": "x1", "name": "bad", "digest": "é" * 64, "created": "now"},
        {"key_id": "x2", "name": "short", "digest": "abc", "created": "now"},
        {"name": "no id", "digest": "a" * 64, "created": "now"},
        "not a dict",
    ]
    caplog.clear()
    keys = keys_from_options({"client_keys": stored})
    assert keys == [CLIENT_KEY]
    warnings = [r for r in caplog.records if "malformed" in r.getMessage()]
    assert len(warnings) == 1

    # Even a bad key that bypassed the loader cannot make verification raise.
    bad = replace(CLIENT_KEY, key_id="raw", digest="é" * 64)
    hass.data[DOMAIN][SHARE_CONTEXT_KEY] = replace(primary_setup, keys=[bad, CLIENT_KEY])
    client = await hass_client_no_auth()
    assert (await get(client, "library", OTHER_KEY)).status == 401
    assert (await get(client, "library", KEY)).status == 200


async def test_register_share_views_is_idempotent(http_ready):
    register_share_views(http_ready)
    register_share_views(http_ready)


async def test_library_carries_focus_and_a_focus_change_is_a_delta(
    primary_setup, hass_client_no_auth
):
    """2.0.4: ``focus`` rides the share API; changing it is a library change."""
    import json as _json

    client = await hass_client_no_auth()
    body = await (await get(client, "library", KEY)).json()
    assert all("focus" in row for row in body["rows"])
    focus = {"box": [0.3, 0.0, 0.7, 0.7], "source": "ai"}
    with closing(sqlite3.connect(primary_setup.db_path)) as conn:
        conn.execute("UPDATE local_art SET focus = ? WHERE name = 'a.jpg'", (_json.dumps(focus),))
        conn.commit()
    delta = await (
        await get(client, f"library?since={body['revision']}&epoch={body['epoch']}", KEY)
    ).json()
    assert [row["name"] for row in delta["rows"]] == ["a.jpg"]
    assert _json.loads(delta["rows"][0]["focus"]) == focus


# --- the minimum client version ---------------------------------------------

MIN_HEADER = "X-Frame-Curator-Min-Client"


async def test_library_200_has_min_client_header(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()

    response = await get(client, "library", KEY)

    body = await response.json()
    assert response.status == 200
    assert response.headers[MIN_HEADER] == "4.8.0"
    assert response.headers["ETag"] == f'"{body["epoch"]}-{body["revision"]}"'


async def test_library_304_has_min_client_header(primary_setup, hass_client_no_auth):
    client = await hass_client_no_auth()
    etag = (await get(client, "library", KEY)).headers["ETag"]

    response = await get(client, "library", KEY, {"If-None-Match": etag})

    assert response.status == 304
    assert response.headers[MIN_HEADER] == "4.8.0"
    assert response.headers["ETag"] == etag


@pytest.mark.no_library
@pytest.mark.skipif(sys.platform != "linux", reason="Linux ext4 and flock")
async def test_enrolled_library_200_and_304_have_min_client_header(hass, enrolled_service, hass_client_no_auth):
    storage, _entry, _original, token = enrolled_service
    client = await hass_client_no_auth()

    first = await get(client, "library", token)
    assert first.status == 200
    assert first.headers[MIN_HEADER] == "4.8.0"

    second = await get(client, "library", token, {"If-None-Match": first.headers["ETag"]})
    assert second.status == 304
    assert second.headers[MIN_HEADER] == "4.8.0"
    assert second.headers["ETag"] == first.headers["ETag"]

    # A digest without proof takes the ETag away; the header stays.
    Image.new("RGB", (8, 11), "green").save(storage.library / "known.png")
    redacted = await get(client, "library", token)
    assert redacted.status == 200
    assert "ETag" not in redacted.headers
    assert redacted.headers[MIN_HEADER] == "4.8.0"


async def _read_twice(client, key) -> None:
    """The client reads the header from the real views, on the 200 and on the 304."""
    source = ShareClient(client.session, str(client.make_url("")), key)
    change = await source.fetch_changes(None, None, None)
    assert source.min_client_version == "4.8.0"
    source.min_client_version = None
    assert await source.fetch_changes(change["revision"], change["epoch"], change["etag"]) is None
    assert source.min_client_version == "4.8.0"


async def test_client_reads_the_header_the_primary_sends(primary_setup, hass_client_no_auth):
    await _read_twice(await hass_client_no_auth(), KEY)


@pytest.mark.no_library
@pytest.mark.skipif(sys.platform != "linux", reason="Linux ext4 and flock")
async def test_client_reads_the_header_an_enrolled_primary_sends(hass, enrolled_service, hass_client_no_auth):
    await _read_twice(await hass_client_no_auth(), enrolled_service[-1])


async def test_old_style_client_is_unaffected(primary_setup, hass_client_no_auth):
    """A 4.7.0 client sends Authorization and If-None-Match, and reads status, body and ETag."""
    with closing(sqlite3.connect(primary_setup.db_path)) as conn:
        expected = json.loads(json.dumps(asdict(changes_since(conn, None, None))))
    etag = f'"{expected["epoch"]}-{expected["revision"]}"'
    client = await hass_client_no_auth()

    full = await get(client, "library", KEY, {"If-None-Match": '"stale-0"'})
    assert (full.status, await full.json(), full.headers["ETag"]) == (200, expected, etag)

    unchanged = await get(client, "library", KEY, {"If-None-Match": etag})
    assert (unchanged.status, await unchanged.read(), unchanged.headers["ETag"]) == (304, b"", etag)


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="The release commit raises the manifest version")
def test_min_client_version_is_not_above_this_release():
    from custom_components.frame_curator.const import MIN_CLIENT_VERSION

    manifest = Path(__file__).parents[1] / "custom_components" / "frame_curator" / "manifest.json"
    assert AwesomeVersion(MIN_CLIENT_VERSION) <= AwesomeVersion(json.loads(manifest.read_text())["version"])
