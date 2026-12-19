"""Upload fault mitigations: chunked D2D socket and upload circuit breaker."""

from __future__ import annotations

import socket

from custom_components.frame_curator import api


class _FakeSocket:
    def __init__(self):
        self.sends: list[bytes] = []
        self.shutdowns: list[int] = []
        self.closed = 0

    def sendall(self, data: bytes) -> None:
        self.sends.append(bytes(data))

    def shutdown(self, how: int) -> None:
        self.shutdowns.append(how)

    def close(self) -> None:
        self.closed += 1


class _FakeArt:
    def __init__(self, sock):
        self.sock = sock
        self.opened = 0

    def _open_d2d_socket(self, _conn_info):
        self.opened += 1
        return self.sock


def test_chunked_socket_splits_large_writes_and_half_closes():
    inner = _FakeSocket()
    sock = api._ChunkedSocket(inner, chunk_size=4, close_grace=0)
    sock.sendall(b"abcdefghij")
    assert inner.sends == [b"abcd", b"efgh", b"ij"]
    sock.close()
    assert inner.shutdowns == [socket.SHUT_WR]
    assert inner.closed == 1
    sock.close()
    assert inner.shutdowns == [socket.SHUT_WR]
    assert inner.closed == 1


def test_chunked_socket_sends_small_payload_in_one_chunk():
    inner = _FakeSocket()
    sock = api._ChunkedSocket(inner, chunk_size=api.UPLOAD_CHUNK_BYTES, close_grace=0)
    sock.sendall(b"small")
    assert inner.sends == [b"small"]


def test_wrap_upload_socket_wraps_the_art_open_socket():
    inner = _FakeSocket()
    art = _FakeArt(inner)
    api._wrap_upload_socket(art)
    sock = art._open_d2d_socket({})
    assert isinstance(sock, api._ChunkedSocket)
    payload = b"x" * (api.UPLOAD_CHUNK_BYTES + 1)
    sock.sendall(payload)
    assert b"".join(inner.sends) == payload
    assert [len(part) for part in inner.sends] == [api.UPLOAD_CHUNK_BYTES, 1]
    sock.close()
    assert inner.closed == 1
