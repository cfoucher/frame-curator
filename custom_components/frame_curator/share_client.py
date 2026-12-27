"""Client for the library primary's share API.

Every box (the primary itself over loopback, and each client) reads change
sets, full images and thumbnails through this client. The client key travels
only in the ``Authorization`` header; it never appears in an exception
message or a log line.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, BinaryIO, Literal
from urllib.parse import quote

import aiohttp
from aiohttp import hdrs

from .const import MIN_CLIENT_HEADER

_VERSION = re.compile(r"\d{1,5}\.\d{1,5}\.\d{1,5}", re.ASCII)
SHARE_PATH = "/api/frame_curator/share"
LIBRARY_TIMEOUT = aiohttp.ClientTimeout(total=30)
IMAGE_TIMEOUT = aiohttp.ClientTimeout(connect=30, sock_connect=30, sock_read=30)
THUMB_TIMEOUT = aiohttp.ClientTimeout(total=30)
CHUNK_SIZE = 256 * 1024
_IMAGE_DEADLINE_MIN = 60
_IMAGE_DEADLINE_MAX = 600
_IMAGE_BYTES_PER_SECOND = 64 * 1024

_TIMEOUTS = {"image": IMAGE_TIMEOUT, "thumb": THUMB_TIMEOUT}


class SourceError(Exception):
    """The library source could not be read.

    ``status`` is the HTTP status for a refused request, or None for a
    transport failure (timeout, connection error, bad body).
    """

    def __init__(
        self, message: str, status: int | None = None, *, file_specific: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.file_specific = file_specific


class DownloadTooLarge(SourceError):
    """The body exceeded the byte limit for this transfer."""


def _min_client_version(headers: Mapping[str, str]) -> str | None:
    """The source's minimum client version, or None when absent or malformed."""
    value = headers.get(MIN_CLIENT_HEADER, "")
    return value if _VERSION.fullmatch(value) else None


def _write_chunk(handle: BinaryIO, chunk: bytes) -> None:
    """Write one chunk; runs in the executor."""
    handle.write(chunk)


def _open_for_write(dest: Path) -> BinaryIO:
    return open(dest, "wb")  # noqa: SIM115 - closed by the caller


class ShareClient:
    """Read the share API of one library source."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        key: str,
        verify_ssl: bool = True,
    ) -> None:
        self._session = session
        self._base = base_url.rstrip("/") + SHARE_PATH
        self._key = key
        self._verify_ssl = verify_ssl
        # What the last library reply with status 200 or 304 said.
        self.min_client_version: str | None = None

    def __repr__(self) -> str:
        return f"ShareClient({self._base!r})"

    def _headers(self) -> dict[str, str]:
        return {hdrs.AUTHORIZATION: f"Bearer {self._key}"}

    async def fetch_changes(
        self, since: int | None, epoch: str | None, etag: str | None
    ) -> dict[str, Any] | None:
        """Return the change set since ``since``, or None when unchanged (304).

        The returned dict is the decoded body plus ``"etag"``, the response
        ETag (or None if the source sent none).
        """
        params: dict[str, str] = {}
        if since is not None:
            params["since"] = str(since)
        if epoch is not None:
            params["epoch"] = epoch
        headers = self._headers()
        if etag is not None:
            headers[hdrs.IF_NONE_MATCH] = etag

        try:
            async with self._session.get(
                f"{self._base}/library",
                params=params or None,
                headers=headers,
                timeout=LIBRARY_TIMEOUT,
                ssl=self._verify_ssl,
            ) as resp:
                if resp.status not in (200, 304):
                    raise SourceError(
                        f"library source returned HTTP {resp.status}", resp.status
                    )
                # Before the body: a box that is too old may not be able to read it.
                self.min_client_version = _min_client_version(resp.headers)
                if resp.status == 304:
                    return None
                body = await resp.json()
                response_etag = resp.headers.get(hdrs.ETAG)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise SourceError(
                f"library source unreachable ({type(err).__name__})"
            ) from err

        if not isinstance(body, dict):
            raise SourceError("library source returned a non-object change set")
        body["etag"] = response_etag
        return body

    @asynccontextmanager
    async def stream(
        self, kind: Literal["image", "thumb"], name: str, *, published_only: bool = False,
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """Open ``kind/name`` and yield the 200 response for the caller to read.

        Opening errors become ``SourceError`` (with the status for a refused
        request). Errors raised while the caller reads the body or writes it
        elsewhere propagate unchanged. The response is released on exit.
        """
        timeout = _TIMEOUTS.get(kind)
        if timeout is None:
            raise ValueError(f"unknown download kind: {kind!r}")
        url = f"{self._base}/{kind}/{quote(name, safe='')}"
        if published_only:
            url += "?published_only=1"
        try:
            resp = await self._session.get(
                url, headers=self._headers(), timeout=timeout, ssl=self._verify_ssl
            )
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SourceError(
                f"library source unreachable ({type(err).__name__})"
            ) from err
        try:
            if resp.status != 200:
                raise SourceError(
                    f"library source returned HTTP {resp.status} for {kind}",
                    resp.status,
                )
            yield resp
        finally:
            resp.release()

    async def download(
        self,
        kind: Literal["image", "thumb"],
        name: str,
        dest: Path,
        max_bytes: int | None = None,
        *,
        width: int | None = None,
    ) -> int:
        """Stream ``kind/name`` into ``dest`` and return the bytes written.

        ``width`` asks for that preview size instead of the default one.

        ``dest`` is written directly (callers pass a ``.part`` path and own
        its cleanup). Nothing is created on a non-200 response. When
        ``max_bytes`` is given, a body longer than that aborts the download
        with ``DownloadTooLarge`` instead of filling the disk. Images also have
        a deadline for the whole transfer. Local write errors propagate unchanged.
        """
        timeout = _TIMEOUTS.get(kind)
        if timeout is None:
            raise ValueError(f"unknown download kind: {kind!r}")
        url = f"{self._base}/{kind}/{quote(name, safe='')}"
        if width is not None:
            url += f"?width={width}"
        loop = asyncio.get_running_loop()
        deadline_seconds = None
        if kind == "image":
            deadline_seconds = _IMAGE_DEADLINE_MAX
            if max_bytes is not None:
                # Use the expected byte count or the remaining cache budget.
                seconds_at_min_rate = max_bytes / _IMAGE_BYTES_PER_SECOND
                deadline_seconds = min(_IMAGE_DEADLINE_MAX, max(_IMAGE_DEADLINE_MIN, seconds_at_min_rate))
        deadline = asyncio.timeout(deadline_seconds)
        open_job = None
        written = 0

        try:
            async with deadline, self._session.get(
                url, headers=self._headers(), timeout=timeout, ssl=self._verify_ssl
            ) as resp:
                if resp.status != 200:
                    raise SourceError(
                        f"library source returned HTTP {resp.status} for {kind}",
                        resp.status,
                    )
                open_job = loop.run_in_executor(None, _open_for_write, dest)
                handle = await asyncio.shield(open_job)
                async for chunk in resp.content.iter_chunked(CHUNK_SIZE):
                    written += len(chunk)
                    if max_bytes is not None and written > max_bytes:
                        raise DownloadTooLarge(
                            f"{kind} body exceeds the expected {max_bytes} bytes"
                        )
                    await loop.run_in_executor(None, _write_chunk, handle, chunk)
        except (aiohttp.ClientError, TimeoutError) as err:
            if deadline.expired():
                raise SourceError("image download exceeded its deadline", file_specific=True) from err
            if kind == "image" and written and isinstance(err, TimeoutError):
                raise SourceError("image download timed out", file_specific=True) from err
            raise SourceError(
                f"library source unreachable ({type(err).__name__})"
            ) from err
        finally:
            if open_job is not None:
                # Settle the open even if the deadline expired during it.
                try:
                    handle = await open_job
                except (OSError, ValueError):
                    pass  # The open error already propagated from the transfer.
                else:
                    await loop.run_in_executor(None, handle.close)
        return written
