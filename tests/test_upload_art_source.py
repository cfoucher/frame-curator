"""Tests for upload_art image sourcing: http(s) URL vs local path."""
import asyncio
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, call, patch

import pytest
from aiohttp import ClientPayloadError, ClientResponseError
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from PIL import Image
from yarl import URL

from custom_components.frame_curator import art_mode_on, async_setup, async_setup_entry
from custom_components.frame_curator.api import SamsungFrameClient, TvAsleepError
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.health import FrameHealth
from tests.ha_helpers import MockConfigEntry

from .test_upload_faults import _fake_samsungtvws, _FakeTV, _jpeg, _UploadArt

_DEFAULT_CONTENT_LENGTH = object()


class _FakeContent:
    """Minimal streamed response body."""

    def __init__(self, chunks: list[bytes]):
        self._chunks = chunks

    async def iter_chunked(self, _chunk_size: int):
        for chunk in self._chunks:
            yield chunk


class _FakeResponse:
    """Minimal aiohttp response stand-in (async context manager body)."""

    def __init__(
        self,
        data: bytes,
        content_length: int | None | object = _DEFAULT_CONTENT_LENGTH,
        chunks: list[bytes] | None = None,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
    ):
        self.content_length = (
            len(data) if content_length is _DEFAULT_CONTENT_LENGTH else content_length
        )
        self.content = _FakeContent(chunks if chunks is not None else [data])
        self.status = status
        self.headers = headers or {}


class _FakeGet:
    def __init__(self, resp: _FakeResponse):
        self._resp = resp

    async def __aenter__(self) -> _FakeResponse:
        return self._resp

    async def __aexit__(self, *exc) -> bool:
        return False


class _FakeSession:
    def __init__(self, resp: _FakeResponse | list[_FakeResponse]):
        self._responses = list(resp) if isinstance(resp, list) else [resp]
        self.requested_url = None
        self.requested_urls = []
        self.timeout = None
        self.allow_redirects = None

    def get(self, url, *, timeout, allow_redirects, raise_for_status):
        self.requested_url = url
        self.requested_urls.append(url)
        self.timeout = timeout
        self.allow_redirects = allow_redirects
        response = self._responses.pop(0)
        if raise_for_status:
            response.raise_for_status()
        return _FakeGet(response)


@pytest.fixture
async def upload_service(hass):
    """Register upload_art with the TV and network boundaries replaced."""
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    client = MagicMock()
    client.host = "frame.local"
    client.token = "token"
    client.async_connect_and_pair = AsyncMock()
    client.async_initialize_database = AsyncMock()
    client.async_get_artmode_status = AsyncMock()
    client.async_send_key = AsyncMock()
    client.async_set_artmode = AsyncMock()
    client.async_upload_image = AsyncMock()
    client.async_track_art = AsyncMock()
    client.async_delete_content = AsyncMock()
    client.async_delete_art = AsyncMock()
    client.async_read_local_art = AsyncMock()

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "frame.local", "token": "token"},
        options={"use_power_key_on_off": True},
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.frame_curator.api.SamsungFrameClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
        patch(
            "custom_components.frame_curator.frame_runtime.FrameRuntime.attach_poll",
            MagicMock(),
        ),
        patch("homeassistant.components.websocket_api.async_register_command"),
    ):
        assert await async_setup_entry(hass, entry)

    yield client


@pytest.fixture
def local_image(hass, monkeypatch):
    library = Path(hass.config.path())
    (library / "sunset.png").write_bytes(b"LOCALIMAGE")
    monkeypatch.setattr("custom_components.frame_curator.file_access.bare_name_root", lambda _: (library, False))
    return "sunset.png"


async def test_upload_art_is_a_one_off_upload(hass, upload_service):
    """upload_art uploads and shows; trimming is left to the frame's next fill."""
    hass.config.allowlist_external_urls.add("https://render.local/")
    upload_service.async_upload_image.return_value = "MY-UPLOADED"
    session = _FakeSession(_FakeResponse(b"JPEGDATA"))
    with patch(
        "homeassistant.helpers.aiohttp_client.async_get_clientsession",
        return_value=session,
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://render.local/art.jpg"},
            blocking=True,
        )

    upload_service.async_upload_image.assert_awaited_once()
    assert upload_service.async_upload_image.await_args.kwargs.get("select", True) is True
    upload_service.async_delete_content.assert_not_awaited()


@pytest.mark.parametrize(
    ("reuse", "selection_failed"),
    [(False, False), (True, False), (False, True)],
    ids=["new", "reused", "unconfirmed"],
)
async def test_upload_art_clears_rotation_only_on_confirmed_display(
    hass, upload_service, tmp_path, reuse, selection_failed
):
    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(tmp_path / "frame.db"))
    source = "https://render.local/art.jpg"
    if reuse:
        await client.async_track_art("MY_OK", source_file=source)
    art = _UploadArt(select_error=TimeoutError("selection hung") if selection_failed else None)
    upload_service.health = client.health
    upload_service.async_upload_image.side_effect = client.async_upload_image
    client.health.rotation(False)
    client.health.rotation(False)

    hass.config.allowlist_external_urls.add(source)
    with (
        patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}),
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=_FakeSession(_FakeResponse(_jpeg())),
        ),
    ):
        result = await hass.services.async_call(
            DOMAIN, "upload_art", {"path": source}, blocking=True, return_response=True
        )

    assert result == {"content_id": "MY_OK", "content_ids": ["MY_OK"]}
    assert art.upload_calls == (0 if reuse else 1)
    assert art.select_calls == 1
    assert client.health.causes == ({"rotation"} if selection_failed else set())


@pytest.mark.parametrize("error", [ConnectionRefusedError("refused"), TimeoutError("hung")], ids=["refused", "timeout"])
@pytest.mark.parametrize("power", ["on", "standby", None], ids=["awake", "standby", "unreachable"])
async def test_upload_art_failures_count_only_for_a_tv_that_is_on(hass, upload_service, tmp_path, error, power):
    """The action has no Art Mode gate: it can be sent to a sleeping TV."""
    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(tmp_path / "frame.db"))
    upload_service.health = client.health
    upload_service.async_upload_image.side_effect = client.async_upload_image
    art = _UploadArt(upload_error=error)

    class PoweredTV(_FakeTV):
        def rest_device_info(self):
            if power is None:
                raise ConnectionError("no route to host")
            return {"device": {"PowerState": power}}

    _FakeTV.current_art = art
    source = "https://render.local/art.jpg"
    hass.config.allowlist_external_urls.add(source)
    with (
        patch.dict(sys.modules, {"samsungtvws": SimpleNamespace(SamsungTVWS=PoweredTV)}),
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=_FakeSession([_FakeResponse(_jpeg()), _FakeResponse(_jpeg())]),
        ),
    ):
        for _ in range(2):
            with pytest.raises(HomeAssistantError):
                await hass.services.async_call(DOMAIN, "upload_art", {"path": source}, blocking=True)

    assert art.upload_calls == 2
    assert client.health.causes == ({"upload"} if power == "on" else set())


async def test_upload_art_accepts_case_insensitive_https_scheme(hass, upload_service):
    """The public service accepts URL schemes regardless of letter case."""
    hass.config.allowlist_external_urls.add("https://render.local/")
    resp = _FakeResponse(b"JPEGDATA")
    session = _FakeSession(resp)
    with patch(
        "homeassistant.helpers.aiohttp_client.async_get_clientsession",
        return_value=session,
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "HTTPS://render.local/wakeup.jpg?cache=42"},
            blocking=True,
        )

    assert session.requested_url == "HTTPS://render.local/wakeup.jpg?cache=42"
    assert session.timeout.total == 30
    upload_service.async_upload_image.assert_awaited_once_with(
        b"JPEGDATA",
        matte="none",
        source_file="HTTPS://render.local/wakeup.jpg?cache=42",
        tags=None,
        on_displayed=ANY,
        require_awake=True,
    )
    upload_service.async_track_art.assert_not_awaited()


async def test_upload_art_rejects_an_untrusted_remote_host(hass, upload_service):
    """The public service must not contact a URL outside HA's allowlist."""
    resp = _FakeResponse(b"JPEGDATA")
    session = _FakeSession(resp)

    with (
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(ServiceValidationError, match="allowlist_external_urls"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://untrusted.example/image.jpg"},
            blocking=True,
        )

    assert session.requested_url is None
    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_rejects_credentials_in_a_remote_url(hass, upload_service):
    """A trusted host still cannot receive credentials embedded in its URL."""
    hass.config.allowlist_external_urls.add("https://render.local/")
    session = _FakeSession(_FakeResponse(b"JPEGDATA"))

    with (
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(ServiceValidationError, match="credentials"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://user:secret@render.local/image.jpg"},
            blocking=True,
        )

    assert session.requested_urls == []


async def test_upload_art_rejects_an_unsupported_remote_scheme(hass, upload_service):
    """URL-like sources must use HTTP or HTTPS."""
    with pytest.raises(ServiceValidationError, match="Unsupported image URL scheme"):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "ftp://render.local/image.jpg"},
            blocking=True,
        )

    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_revalidates_redirects_before_following_them(
    hass,
    upload_service,
):
    """A trusted source cannot redirect the shared client to an untrusted host."""
    hass.config.allowlist_external_urls.add("https://render.local/")
    session = _FakeSession(
        [
            _FakeResponse(
                b"",
                status=302,
                headers={"Location": "https://untrusted.example/image.jpg"},
            ),
            _FakeResponse(b"ESCAPED"),
        ]
    )

    with (
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(ServiceValidationError, match="allowlist_external_urls"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://render.local/start.jpg"},
            blocking=True,
        )

    assert session.requested_urls == ["https://render.local/start.jpg"]
    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_follows_a_trusted_relative_redirect(hass, upload_service):
    """Redirect validation preserves legitimate renderer redirects."""
    hass.config.allowlist_external_urls.add("https://render.local/")
    session = _FakeSession(
        [
            _FakeResponse(b"", status=302, headers={"Location": "/final.jpg"}),
            _FakeResponse(b"JPEGDATA"),
        ]
    )

    with (
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=session,
        ),
        patch(
            "custom_components.frame_curator.asyncio.timeout",
            wraps=asyncio.timeout,
        ) as total_timeout,
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://render.local/start.jpg"},
            blocking=True,
        )

    assert session.requested_urls == [
        "https://render.local/start.jpg",
        "https://render.local/final.jpg",
    ]
    assert session.allow_redirects is False
    total_timeout.assert_called_once_with(30)
    upload_service.async_upload_image.assert_awaited_once_with(
        b"JPEGDATA",
        matte="none",
        source_file="https://render.local/start.jpg",
        tags=None,
        on_displayed=ANY,
        require_awake=True,
    )


async def test_upload_art_reports_only_http_status_after_a_redirect(hass, upload_service, caplog):
    hass.config.allowlist_external_urls.add("https://render.local/")
    redirect = "https://render.local/final.jpg?sig=test-private-value"
    denied = _FakeResponse(b"", status=403)
    denied.raise_for_status = MagicMock(side_effect=ClientResponseError(
        SimpleNamespace(real_url=URL(redirect)), (), status=403, message="Forbidden",
    ))
    session = _FakeSession([_FakeResponse(b"", status=302, headers={"Location": redirect}), denied])

    with (
        patch("homeassistant.helpers.aiohttp_client.async_get_clientsession", return_value=session),
        pytest.raises(ServiceValidationError, match="HTTP 403") as error,
    ):
        await hass.services.async_call(
            DOMAIN, "upload_art", {"path": "https://render.local/start.jpg"}, blocking=True,
        )

    assert "test-private-value" not in str(error.value)
    assert "test-private-value" not in caplog.text
    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_reports_only_client_error_type(hass, upload_service, caplog):
    hass.config.allowlist_external_urls.add("https://render.local/")
    url = "https://render.local/art.jpg?sig=test-private-value"
    response = _FakeResponse(b"partial")

    async def broken_stream(_size):
        yield b"partial"
        raise ClientPayloadError(f"Disconnected from {url}")

    response.content.iter_chunked = broken_stream
    session = _FakeSession(response)
    with (
        patch("homeassistant.helpers.aiohttp_client.async_get_clientsession", return_value=session),
        pytest.raises(ServiceValidationError, match="ClientPayloadError") as error,
    ):
        await hass.services.async_call(DOMAIN, "upload_art", {"path": url}, blocking=True)

    assert error.value.__suppress_context__
    assert error.value.__cause__ is None
    assert "test-private-value" not in str(error.value)
    assert "test-private-value" not in caplog.text
    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_rejects_declared_oversized_download(hass, upload_service):
    """The public service rejects a remote image larger than 20 MiB."""
    hass.config.allowlist_external_urls.add("https://render.local/")
    resp = _FakeResponse(b"", content_length=20 * 1024 * 1024 + 1)
    session = _FakeSession(resp)

    with (
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(ServiceValidationError, match="20 MiB"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://render.local/oversized.jpg"},
            blocking=True,
        )

    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_rejects_streamed_oversized_download(hass, upload_service):
    """The size limit also applies when the server omits Content-Length."""
    hass.config.allowlist_external_urls.add("https://render.local/")
    one_mib = b"x" * (1024 * 1024)
    resp = _FakeResponse(b"", content_length=None, chunks=[one_mib] * 21)
    session = _FakeSession(resp)

    with (
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(ServiceValidationError, match="20 MiB"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://render.local/streamed.jpg"},
            blocking=True,
        )

    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_rejects_url_without_filename(hass, upload_service):
    """A remote source needs a filename that can be tracked on the TV."""
    resp = _FakeResponse(b"JPEGDATA")
    session = _FakeSession(resp)

    with (
        patch(
            "homeassistant.helpers.aiohttp_client.async_get_clientsession",
            return_value=session,
        ),
        pytest.raises(ServiceValidationError, match="filename"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://render.local/"},
            blocking=True,
        )

    assert session.requested_url is None
    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_keeps_local_filename_behavior(hass, upload_service, local_image):
    """A bare filename still resolves through the existing local file path."""
    await hass.services.async_call(DOMAIN, "upload_art", {"path": local_image}, blocking=True)

    upload_service.async_upload_image.assert_awaited_once_with(
        b"LOCALIMAGE",
        matte="none",
        source_file="sunset.png",
        tags=None,
        on_displayed=ANY,
        require_awake=True,
    )
    upload_service.async_track_art.assert_not_awaited()


async def test_upload_art_accepts_a_tracked_opaque_library_id(hass, upload_service):
    """The gallery can upload a tracked item without exposing its filesystem path."""
    media_id = f"local-{'a' * 64}"
    upload_service.async_read_local_art.return_value = {
        "data": b"TRACKEDIMAGE",
        "path": "/media/frame/library/tracked.png",
        "content_type": "image/png",
    }

    await hass.services.async_call(
        DOMAIN,
        "upload_art",
        {"path": media_id},
        blocking=True,
    )

    upload_service.async_read_local_art.assert_awaited_once_with(media_id)
    upload_service.async_upload_image.assert_awaited_once_with(
        b"TRACKEDIMAGE",
        matte="none",
        source_file="/media/frame/library/tracked.png",
        tags=None,
        on_displayed=ANY,
        require_awake=True,
    )


async def test_upload_art_reads_a_file_through_the_config_alias(
    hass,
    upload_service,
):
    """The documented /config path remains compatible after canonicalization."""
    image_path = Path(hass.config.path("www", "frame-test.png"))
    image_path.parent.mkdir(parents=True, exist_ok=True)
    image_path.write_bytes(b"CONFIGIMAGE")

    await hass.services.async_call(
        DOMAIN,
        "upload_art",
        {"path": "/config/www/frame-test.png"},
        blocking=True,
    )

    upload_service.async_upload_image.assert_awaited_once_with(
        b"CONFIGIMAGE",
        matte="none",
        source_file="/config/www/frame-test.png",
        tags=None,
        on_displayed=ANY,
        require_awake=True,
    )


@pytest.fixture
def oversized_local_image(hass):
    path = Path(hass.config.path("oversized.jpg"))
    with path.open("wb") as handle:
        handle.truncate(20 * 1024 * 1024 + 1)
    return path


async def test_upload_art_rejects_an_oversized_local_file(hass, upload_service, oversized_local_image):
    with pytest.raises(ServiceValidationError, match="20 MiB"):
        await hass.services.async_call(
            DOMAIN, "upload_art", {"path": str(oversized_local_image)}, blocking=True,
        )

    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_rejects_config_traversal(hass, upload_service):
    """A /config alias cannot escape into a similarly named sibling directory."""
    with pytest.raises(ServiceValidationError, match="outside the allowed"):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "/config/../config-secret/credentials.png"},
            blocking=True,
        )

    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_rejects_absolute_prefix_collision(hass, upload_service):
    """A directory whose name merely starts with the config root is not trusted."""
    config_root = Path(hass.config.path())
    outside = config_root.with_name(f"{config_root.name}-secret") / "art.png"

    with pytest.raises(ServiceValidationError, match="outside the allowed"):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": str(outside)},
            blocking=True,
        )

    upload_service.async_upload_image.assert_not_awaited()


async def test_upload_art_returns_real_tv_content_id(hass, upload_service, local_image):
    """Callers can request the exact content ID as a service response."""
    upload_service.async_upload_image.return_value = "MY-CONTENT-123"

    response = await hass.services.async_call(
        DOMAIN,
        "upload_art",
        {"path": local_image, "tags": "morning"},
        blocking=True,
        return_response=True,
    )

    assert response == {
        "content_id": "MY-CONTENT-123",
        "content_ids": ["MY-CONTENT-123"],
    }


@pytest.mark.parametrize("failure", [
    TimeoutError("TV timed out: https://render.local/art.jpg?sig=private-value"), None,
])
async def test_upload_art_reports_a_failed_target_after_attempting_the_others(
    hass, upload_service, failure, caplog
):
    if failure is not None:
        upload_service.async_upload_image.side_effect = failure
    else:
        upload_service.async_upload_image.return_value = None
    second = SimpleNamespace(
        host="second-frame.local", async_upload_image=AsyncMock(return_value="SECOND-ID"),
        health=FrameHealth(),
    )
    targets = [
        SimpleNamespace(runtime=SimpleNamespace(client=client), entry=SimpleNamespace(options={}))
        for client in (upload_service, second)
    ]
    source = Path(hass.config.path("art.jpg"))
    source.write_bytes(b"JPEG")
    with patch(
        "custom_components.frame_curator.async_resolve_action_targets", return_value=targets
    ), pytest.raises(HomeAssistantError, match=r"frame\.local") as error:
        await hass.services.async_call(
            DOMAIN, "upload_art", {"path": str(source)}, blocking=True, return_response=True
        )
    second.async_upload_image.assert_awaited_once()
    assert "second-frame.local: SECOND-ID" in str(error.value)
    if failure is not None:
        assert "frame.local: TimeoutError" in str(error.value)
    assert "private-value" not in str(error.value)
    assert "private-value" not in caplog.text


@pytest.mark.parametrize(("paused", "message"), [
    (False, "The TV is asleep or off the network"),
    (True, "uploads paused after repeated timeouts (50 s left)"),
])
async def test_upload_art_keeps_safe_user_facing_errors(hass, upload_service, caplog, paused, message):
    url = "https://render.local/art.jpg?sig=private-value"
    hass.config.allowlist_external_urls.add("https://render.local/")
    session = _FakeSession(_FakeResponse(b"JPEGDATA"))

    async def asleep(*_args, **_kwargs):
        raise TvAsleepError from TimeoutError(f"TV timed out for {url}")

    client = SamsungFrameClient(hass, "frame.local")
    client._upload_paused_until = 1050.0
    upload_service.async_upload_image.side_effect = client.async_upload_image if paused else asleep
    with (
        patch("custom_components.frame_curator.api.monotonic", return_value=1000.0),
        patch("homeassistant.helpers.aiohttp_client.async_get_clientsession", return_value=session),
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call(DOMAIN, "upload_art", {"path": url}, blocking=True)

    assert str(error.value) == f"Upload failed on frame.local: {message}"
    assert "private-value" not in caplog.text


@pytest.mark.parametrize(("valid_image", "detail"), [
    (True, "Image dimensions exceed the 3-pixel limit"),
    (False, "cannot decode image"),
])
async def test_upload_art_reports_safe_decode_details(hass, upload_service, caplog, valid_image, detail):
    output = BytesIO()
    Image.new("RGB", (2, 2)).save(output, "PNG")
    body = output.getvalue() if valid_image else b"invalid artwork"
    url = "https://render.local/art.png?sig=test-private-value"
    hass.config.allowlist_external_urls.add("https://render.local/")
    session = _FakeSession(_FakeResponse(body))
    client = SamsungFrameClient(hass, "frame.local")
    upload_service.async_upload_image.side_effect = client.async_upload_image

    with (
        patch("custom_components.frame_curator.image_access.MAX_RENDER_IMAGE_PIXELS", 3),
        patch("homeassistant.helpers.aiohttp_client.async_get_clientsession", return_value=session),
        pytest.raises(HomeAssistantError, match=detail) as error,
    ):
        await hass.services.async_call(DOMAIN, "upload_art", {"path": url}, blocking=True)

    assert detail in caplog.text
    for omitted in ("test-private-value", "BytesIO object"):
        assert omitted not in str(error.value)
        assert omitted not in caplog.text


async def test_upload_art_logs_only_the_source_scheme_host_and_filename(
    hass, upload_service, caplog
):
    hass.config.allowlist_external_urls.add("https://render.local/")
    upload_service.async_upload_image.return_value = "MY-ID"
    session = _FakeSession(_FakeResponse(b"JPEGDATA"))
    with (
        caplog.at_level("DEBUG", logger="custom_components.frame_curator"),
        patch("homeassistant.helpers.aiohttp_client.async_get_clientsession", return_value=session),
    ):
        await hass.services.async_call(
            DOMAIN,
            "upload_art",
            {"path": "https://render.local/private-directory/art.jpg?sig=example-secret#fragment"},
            blocking=True,
        )
    messages = "\n".join(
        record.getMessage() for record in caplog.records if record.name == "custom_components.frame_curator"
    )
    for expected in ("https", "render.local", "art.jpg"):
        assert expected in messages
    for omitted in ("private-directory", "example-secret", "fragment"):
        assert omitted not in messages


async def test_upload_art_tracks_tags_on_the_real_content_id(hass, upload_service, local_image):
    """Tracking inputs travel with the upload instead of a basename upsert."""
    upload_service.async_upload_image.return_value = "MY-CONTENT-123"

    await hass.services.async_call(
        DOMAIN,
        "upload_art",
        {"path": local_image, "tags": "morning"},
        blocking=True,
    )

    upload_service.async_upload_image.assert_awaited_once_with(
        b"LOCALIMAGE",
        matte="none",
        source_file="sunset.png",
        tags="morning",
        on_displayed=ANY,
        require_awake=True,
    )
    upload_service.async_track_art.assert_not_awaited()


async def test_delete_art_reports_a_rejected_identifier(hass, upload_service):
    """The public action clearly rejects an untracked or path-like identifier."""
    upload_service.async_delete_art.return_value = False

    with pytest.raises(ServiceValidationError, match="tracked local artwork"):
        await hass.services.async_call(
            DOMAIN,
            "delete_art",
            {"content_id": "/config/configuration.yaml"},
            blocking=True,
        )


async def test_power_key_wake_requires_explicit_off_status(hass, upload_service):
    """An unknown status must not trigger the toggle-style POWER key."""
    upload_service.async_get_artmode_status.return_value = None
    # 2.1.1: the POWER key path is for a TV in standby (REST not reporting on);
    # an awake or woken TV never gets it.
    upload_service.async_tv_awake = AsyncMock(return_value=False)

    with pytest.raises(TvAsleepError):  # 2.1.1: no status is reported as asleep
        await hass.services.async_call(
            DOMAIN,
            "set_artmode",
            {"enabled": True},
            blocking=True,
        )

    upload_service.async_set_artmode.assert_awaited_once_with(True)
    upload_service.async_send_key.assert_not_awaited()


async def test_power_key_wake_reports_a_tv_that_never_answers(hass, upload_service):
    """2.1.1: set_artmode raises the asleep message instead of succeeding."""
    upload_service.async_get_artmode_status.return_value = None
    upload_service.async_tv_awake = AsyncMock(return_value=True)

    async def _set(enabled, verify=False):
        if verify:  # the unverified first call is only logged by the real client
            raise TvAsleepError

    upload_service.async_set_artmode.side_effect = _set

    with (
        patch.object(art_mode_on, "ART_ON_RETRY_SECONDS", 0.05),
        patch.object(art_mode_on, "ART_ON_RETRY_INTERVAL", 0.02),
        pytest.raises(TvAsleepError),
    ):
        await hass.services.async_call(
            DOMAIN,
            "set_artmode",
            {"enabled": True},
            blocking=True,
        )
    upload_service.async_send_key.assert_not_awaited()


async def test_power_key_wakes_tv_after_explicit_off_status(hass, upload_service):
    """An explicitly off TV gets POWER and Art Mode is reasserted."""
    upload_service.async_get_artmode_status.return_value = "off"
    upload_service.async_tv_awake = AsyncMock(return_value=False)  # standby

    with patch(
        "custom_components.frame_curator.asyncio.sleep",
        AsyncMock(),
    ):
        await hass.services.async_call(
            DOMAIN,
            "set_artmode",
            {"enabled": True},
            blocking=True,
        )

    assert upload_service.async_set_artmode.await_args_list == [
        call(True),
        call(True, verify=True),  # 2.1.1: the reasserted Art Mode is verified
    ]
    upload_service.async_send_key.assert_awaited_once_with("KEY_POWER")
