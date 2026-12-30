"""Local import and explicit later tagging using the real library database."""

import os
from datetime import datetime
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image, JpegImagePlugin

from custom_components.frame_curator import async_setup
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.crop import place
from custom_components.frame_curator.curator import ContentCurator
from custom_components.frame_curator.thumbs import preview_path, render_previews


async def test_normal_sync_accepts_previous_filename_and_link_shapes(hass, tmp_path):
    curator, api, _, library = await prepare(hass, tmp_path)
    linked = library / "linked.png"
    backslash = library / "literal\\name.png"
    for image in (linked, backslash):
        Image.new("RGB", (9, 13), "purple").save(image)
        image.with_name(f"{image.name}.tags.json").write_text('{"tags":["Winter","gallery"]}')
    os.link(linked, tmp_path / "other-link.png")
    summary = await curator.async_sync_library()
    assert summary["added"] == 2
    assert set(await api.async_get_local_art_paths()) == {str(linked), str(backslash)}


async def test_tagging_action_uses_selected_entry_and_reports_result(hass):
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    await async_setup(hass, {})
    target = SimpleNamespace(entry=object(), runtime=SimpleNamespace(client=object()))
    with (
        patch("custom_components.frame_curator.async_resolve_action_targets",
              new_callable=AsyncMock, return_value=[target]),
        patch("custom_components.frame_curator.curator.ContentCurator") as curator,
        patch("homeassistant.components.persistent_notification.async_create") as notify,
    ):
        curator.return_value.async_tag_untagged = AsyncMock(return_value={"tagged": 2, "skipped": 0})
        await hass.services.async_call("frame_curator", "tag_untagged", {}, blocking=True)
        curator.assert_called_once_with(hass, target.entry, target.runtime.client)
        assert "2 tagged" in notify.call_args.args[1]


async def prepare(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    inbox = tmp_path / "inbox"
    library = tmp_path / "library"
    inbox.mkdir(parents=True)
    library.mkdir()
    api = SamsungFrameClient(hass, "frame.local")
    api.set_db_path(str(tmp_path / "tv.db"))
    api.set_local_db_path(str(tmp_path / "local.db"))
    await api.async_initialize_database()
    entry = SimpleNamespace(options={"ai_provider": "none", "inbox_dir": str(inbox), "library_dir": str(library)})
    return ContentCurator(hass, entry, api), api, inbox, library


@pytest.mark.parametrize("ai_enabled", [False, True])
async def test_camera_photo_import_keeps_original_and_sends_only_a_small_jpeg(hass, tmp_path, monkeypatch, ai_enabled):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    photo = inbox / "camera.jpg"
    Image.new("L", (10000, 6000), 120).save(photo, "JPEG")
    original = photo.read_bytes()
    load = JpegImagePlugin.JpegImageFile.load
    decoded_sizes = []

    def observe_decode(image, *args, **kwargs):
        if image.tile:
            decoded_sizes.append(image.size)
        return load(image, *args, **kwargs)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", observe_decode)
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": ["photo"]}))
    if ai_enabled:
        curator._build_analyzer = lambda: (analyzer, "key", None)

    assert (await curator.async_process_inbox())["count"] == 1
    assert (library / photo.name).read_bytes() == original
    assert not photo.exists()
    with api._get_db() as conn:
        row = conn.execute("SELECT width, height, file_size FROM local_art").fetchone()
        assert tuple(row) == (10000, 6000, len(original))
    if ai_enabled:
        (payload,) = analyzer.analyze_image.await_args.args
        with Image.open(BytesIO(payload)) as sent:
            assert sent.format == "JPEG"
            assert sent.size == (2048, 1229)
    else:
        analyzer.analyze_image.assert_not_awaited()
    assert render_previews(library / photo.name, tmp_path / "previews", photo.name)
    thumbnail = preview_path(tmp_path / "previews", photo.name, 420)
    with Image.open(thumbnail) as rendered:
        assert rendered.size == (420, 252)
    out = await api.async_preprocess_image(original)
    with Image.open(BytesIO(out)) as rendered:
        assert rendered.size == (3840, 2160)
    assert decoded_sizes
    assert all(width * height <= 40_000_000 for width, height in decoded_sizes)


async def test_large_png_stays_in_inbox_without_decoding(hass, tmp_path, caplog, monkeypatch):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    photo = inbox / "large.png"
    Image.new("1", (10000, 6000)).save(photo)
    original = photo.read_bytes()
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": ["photo"]}))
    curator._build_analyzer = lambda: (analyzer, "key", None)

    from PIL.PngImagePlugin import PngImageFile

    load = PngImageFile.load
    decoded_sizes = []

    def observe_decode(image, *args, **kwargs):
        decoded_sizes.append(image.size)
        return load(image, *args, **kwargs)

    monkeypatch.setattr(PngImageFile, "load", observe_decode)
    assert await curator.async_process_inbox() == {"count": 0, "skipped": 1}
    assert "large.png" in caplog.text and "40,000,000" in caplog.text
    assert photo.read_bytes() == original
    assert not list(library.iterdir())
    assert not decoded_sizes
    analyzer.analyze_image.assert_not_awaited()
    assert await api.async_get_local_art_paths() == []


@pytest.mark.parametrize("suffix", [".jpg", ".mpo"])
async def test_large_mpo_import_and_upload_use_the_first_frame(hass, tmp_path, monkeypatch, suffix):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    photo = inbox / f"camera{suffix}"
    with Image.new("L", (10000, 6000), 45) as first, Image.new("L", (64, 64), 220) as second:
        first.save(photo, "MPO", save_all=True, append_images=[second])
    with Image.open(photo) as source:
        assert source.format == "MPO"
        assert source.n_frames == 2
    original = photo.read_bytes()
    load = JpegImagePlugin.JpegImageFile.load
    sizes = []

    def observe_decode(image, *args, **kwargs):
        if image.tile and image.format == "MPO":
            sizes.append(image.size)
        return load(image, *args, **kwargs)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "load", observe_decode)
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": ["photo"]}))
    curator._build_analyzer = lambda: (analyzer, "key", None)
    assert (await curator.async_process_inbox())["count"] == 1
    assert (library / photo.name).read_bytes() == original
    assert not photo.exists()
    with api._get_db() as conn:
        assert tuple(conn.execute("SELECT width, height FROM local_art").fetchone()) == (10000, 6000)

    (payload,) = analyzer.analyze_image.await_args.args
    assert render_previews(library / photo.name, tmp_path / "previews", photo.name)
    thumbnail = preview_path(tmp_path / "previews", photo.name, 420)
    upload = await api.async_preprocess_image(original)
    # The import check, the AI copy, the thumbnail and the TV upload.
    assert len(sizes) == 4
    assert all(width * height <= 40_000_000 for width, height in sizes)
    for data, expected in ((payload, (2048, 1229)), (thumbnail.read_bytes(), (420, 252)), (upload, (3840, 2160))):
        with Image.open(BytesIO(data)) as image:
            assert image.size == expected
            assert image.convert("L").getpixel((30, 30)) < 60


async def test_orientation_six_aligns_ai_thumbnail_and_upload(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    source = inbox / "portrait.jpg"
    image = Image.new("RGB", (600, 200), "red")
    image.paste("blue", (300, 0, 600, 200))
    exif = Image.Exif()
    exif[274] = 6
    image.save(source, exif=exif)
    focus = {"source": "ai", "box": [0.2, 0.1, 0.8, 0.3]}
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": ["portrait"], "focus": focus}))
    curator._build_analyzer = lambda: (analyzer, "key", None)

    assert (await curator.async_process_inbox())["count"] == 1
    with api._get_db() as conn:
        assert tuple(conn.execute("SELECT width, height FROM local_art").fetchone()) == (200, 600)
    (payload,) = analyzer.analyze_image.await_args.args
    assert render_previews(library / source.name, tmp_path / "previews", source.name)
    thumbnail = preview_path(tmp_path / "previews", source.name, 420)
    api.set_resize_mode("fit")
    upload = await api.async_preprocess_image((library / source.name).read_bytes())
    for data, size in ((payload, (200, 600)), (thumbnail.read_bytes(), (140, 420)), (upload, (3840, 2160))):
        with Image.open(BytesIO(data)) as rendered:
            assert rendered.size == size
            assert rendered.getexif().get(274, 1) == 1
            top = rendered.getpixel((rendered.width // 2, rendered.height // 4))
            bottom = rendered.getpixel((rendered.width // 2, rendered.height * 3 // 4))
            assert top[0] > 200 and bottom[2] > 200

    api.set_resize_mode("smart")
    placement = place(200, 600, focus, "smart")
    cropped = await api.async_preprocess_image((library / source.name).read_bytes(), placement=placement)
    with Image.open(BytesIO(cropped)) as rendered:
        assert rendered.getpixel((1920, 1800))[0] > 200


async def test_tag_untagged_logs_unreadable_image_name_and_error_type(hass, tmp_path, caplog):
    curator, api, _, library = await prepare(hass, tmp_path)
    photo = library / "deleted.png"
    await api.async_add_local_art(str(photo), "", "", 4, 3, 50)
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": ["photo"]}))
    curator._build_analyzer = lambda: (analyzer, "key", None)

    assert (await curator.async_tag_untagged())["skipped"] == 1
    assert "deleted.png" in caplog.text
    assert "FileNotFoundError" in caplog.text
    analyzer.analyze_image.assert_not_awaited()


async def test_tag_untagged_tags_registered_images_with_nested_inbox(hass, tmp_path):
    curator, api, _, library = await prepare(hass, tmp_path)
    nested_inbox = library / "inbox"
    nested_inbox.mkdir()
    curator.entry.options["inbox_dir"] = str(nested_inbox)
    curator = ContentCurator(hass, curator.entry, api)
    original = library / "registered.png"
    pending = nested_inbox / "pending.png"
    for path in (original, pending):
        Image.new("RGB", (2, 2)).save(path)
    await api.async_add_local_art(str(original), "", "", 2, 2, original.stat().st_size)
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": ["blue"]}))
    curator._build_analyzer = lambda: (analyzer, "key", None)

    assert await curator.async_tag_untagged() == {"tagged": 1, "skipped": 0}
    with api._get_db() as conn:
        assert [tuple(row) for row in conn.execute("SELECT file_path, ai_tags FROM local_art")] == [
            (str(original), "blue"),
        ]
    assert pending.exists()
    analyzer.analyze_image.assert_awaited_once()


@pytest.mark.parametrize("source", ["inbox", "library"])
@pytest.mark.parametrize("ai_enabled", [False, True])
async def test_import_tracks_ai_success(hass, tmp_path, source, ai_enabled):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    image = (inbox if source == "inbox" else library) / "art.png"
    Image.new("RGB", (4, 3)).save(image)
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": [], "description": ""}))
    if ai_enabled:
        curator._build_analyzer = lambda: (analyzer, "key", None)
    with patch("custom_components.frame_curator.curator.create_analyzer") as create:
        result = await (curator.async_process_inbox() if source == "inbox" else curator.async_sync_library())
        create.assert_not_called()
    assert result.get("count", result.get("added")) == 1
    path = str((library / "art.png").resolve())
    assert await api.async_get_untagged_local_art_paths() == ([] if ai_enabled else [path])
    assert (library / "art.png").exists()
    assert not (inbox / "art.png").exists()
    with api._get_db() as conn:
        row = dict(conn.execute("SELECT * FROM local_art").fetchone())
    assert row["tags"] == row["specified_tags"] == row["ai_tags"] == ""
    assert row["ai_tagged_at"] == (row["processed_at"] if ai_enabled else None)


async def test_ai_after_specified(hass, tmp_path):
    curator, api, _inbox, library = await prepare(hass, tmp_path)
    image = library / "art.png"
    Image.new("RGB", (4, 3)).save(image)
    path = str(image)
    focus = {"crop": [0.1, 0.2, 0.7, 0.8], "source": "manual"}
    await api.async_add_local_art(
        path, "", "", 4, 3, image.stat().st_size, focus=focus, specified_tags="winter"
    )
    with api._get_db() as conn:
        conn.execute("UPDATE local_art SET is_favorite=1 WHERE file_path=?", (path,))
        before = dict(conn.execute("SELECT * FROM local_art").fetchone())
    assert before["tags"] == before["specified_tags"] == "winter"
    assert before["ai_tags"] == ""
    assert before["ai_tagged_at"] is None
    assert before["focus"] is not None

    # A normal sync must not classify registered images, even with AI enabled.
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={
        "tags": ["trees", "winter"], "description": "Trees",
        "focus": {"box": [0.2, 0.2, 0.8, 0.9], "source": "ai"},
    }))
    curator._build_analyzer = lambda: (analyzer, "key", None)
    await curator.async_sync_library()
    analyzer.analyze_image.assert_not_awaited()
    assert await curator.async_tag_untagged() == {"tagged": 1, "skipped": 0}
    with api._get_db() as conn:
        after = dict(conn.execute("SELECT * FROM local_art").fetchone())
    # Tagging is a library change, so the revision trigger bumps it.
    assert after["revision"] > before["revision"]
    datetime.fromisoformat(after["ai_tagged_at"])
    assert after == {
        **before,
        "tags": "winter,trees",
        "ai_tags": "trees,winter",
        "ai_tagged_at": after["ai_tagged_at"],
        "description": "Trees",
        "revision": after["revision"],
    }
    assert await curator.async_tag_untagged() == {"tagged": 0, "skipped": 0}
    analyzer.analyze_image.assert_awaited_once()
    assert not await api.async_tag_local_art(path, "replacement", "changed")
    with api._get_db() as conn:
        assert dict(conn.execute("SELECT * FROM local_art").fetchone()) == after


async def test_later_ai_success_without_tags_records_history(hass, tmp_path):
    curator, api, inbox, _library = await prepare(hass, tmp_path)
    Image.new("RGB", (2, 2)).save(inbox / "art.png")
    await curator.async_process_inbox()
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": [], "description": "Snow"}))
    curator._build_analyzer = lambda: (analyzer, "key", None)

    assert await curator.async_tag_untagged() == {"tagged": 1, "skipped": 0}
    assert await api.async_get_untagged_local_art_paths() == []


@pytest.mark.parametrize("provider", ["none", "gemini", "openai", "anthropic", "unknown"])
async def test_tagging_without_configured_analyzer_preserves_library(hass, tmp_path, provider):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    Image.new("RGB", (2, 2)).save(inbox / "art.png")
    await curator.async_process_inbox()
    curator.entry.options["ai_provider"] = provider
    result = await curator.async_tag_untagged()
    assert result["tagged"] == 0
    assert result["error"]
    assert await api.async_get_untagged_local_art_paths() == [str(library / "art.png")]
    if provider != "none":
        Image.new("RGB", (2, 2)).save(inbox / "next.png")
        assert "error" in await curator.async_process_inbox()
        assert (inbox / "next.png").exists()


async def test_later_tagging_failure_keeps_files_and_allows_retry(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    Image.new("RGB", (2, 2)).save(inbox / "art.png")
    await curator.async_process_inbox()
    with api._get_db() as conn:
        before = dict(conn.execute("SELECT * FROM local_art").fetchone())
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"error": "Rate limited", "batch_fatal": True}))
    curator._build_analyzer = lambda: (analyzer, "key", None)
    assert await curator.async_tag_untagged() == {
        "tagged": 0, "skipped": 1, "error": "Stopped: Rate limited", "skipped_images": ["art.png"],
    }
    assert (library / "art.png").exists()
    assert len(await api.async_get_untagged_local_art_paths()) == 1
    with api._get_db() as conn:
        assert dict(conn.execute("SELECT * FROM local_art").fetchone()) == before
    analyzer.analyze_image.return_value = {"tags": ["blue"]}
    assert (await curator.async_tag_untagged())["tagged"] == 1


@pytest.mark.parametrize("source", ["inbox", "library"])
async def test_import_provider_failure_leaves_file_unregistered(hass, tmp_path, source):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    image = (inbox if source == "inbox" else library) / "art.png"
    Image.new("RGB", (2, 2)).save(image)
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"error": "Rate limited", "batch_fatal": True}))
    curator._build_analyzer = lambda: (analyzer, "key", None)

    result = await (curator.async_process_inbox() if source == "inbox" else curator.async_sync_library())

    assert result["error"] == "Stopped: Rate limited"
    assert image.exists()
    assert await api.async_get_local_art_paths() == []


async def test_inbox_import_preserves_a_same_named_library_file(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path)
    original = library / "art.png"
    source = inbox / "art.png"
    Image.new("RGB", (4, 3), "red").save(original)
    Image.new("RGB", (4, 3), "blue").save(source)
    old_bytes = original.read_bytes()
    new_bytes = source.read_bytes()

    assert (await curator.async_process_inbox())["count"] == 1

    imported = library / "art_1.png"
    assert original.read_bytes() == old_bytes
    assert imported.read_bytes() == new_bytes
    assert not source.exists()
    assert await api.async_get_untagged_local_art_paths() == [str(imported)]


async def test_local_mode_validates_files_and_later_tagging_rejects_escaped_paths(hass, tmp_path):
    curator, api, inbox, library = await prepare(hass, tmp_path / "config")
    (inbox / "broken.png").write_bytes(b"not an image")
    assert await curator.async_process_inbox() == {"count": 0, "skipped": 1}
    assert (inbox / "broken.png").exists()
    outside = tmp_path / "outside.png"
    Image.new("RGB", (2, 2)).save(outside)
    await api.async_add_local_art(str(outside), "", "", 2, 2, outside.stat().st_size)
    analyzer = SimpleNamespace(analyze_image=AsyncMock())
    curator._build_analyzer = lambda: (analyzer, "key", None)
    assert await curator.async_tag_untagged() == {"tagged": 0, "skipped": 1}
    analyzer.analyze_image.assert_not_awaited()
