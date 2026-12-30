"""The Shared Inbox gate reads mount records without reinterpretation."""

import io

import pytest

from custom_components.frame_curator import inbox_coordination as gate

_MOUNTINFO = "/proc/self/mountinfo"


def _mountinfo(monkeypatch, data):
    """Supply kernel-format records while leaving real file descriptors alone."""
    builtin_open = open

    def open_file(path, mode="r", *args, **kwargs):
        if path != _MOUNTINFO:
            return builtin_open(path, mode, *args, **kwargs)
        if "b" in mode:
            return io.BytesIO(data)
        return io.TextIOWrapper(
            io.BytesIO(data), encoding=kwargs.get("encoding", "ascii"), errors=kwargs.get("errors", "strict"),
        )

    monkeypatch.setattr("builtins.open", open_file)


def test_local_mount_keeps_control_bytes_in_selected_record(monkeypatch):
    _mountinfo(monkeypatch, b"82 1 8:48 /root\vpart /fotos\rpart rw - ext4 /dev/fixture rw\n")
    monkeypatch.setattr(gate, "_mount_id", lambda _: "82")
    assert gate._require_local_mount(0) == "82"


def test_local_mount_ignores_unrelated_carriage_return_even_before_matching_id(monkeypatch):
    _mountinfo(monkeypatch, (
        b"84 1 8:48 / /another\r82 rw - ext4 /dev/fixture rw\n"
        b"82 1 8:49 / /actual rw - xfs /dev/other rw\n"
    ))
    monkeypatch.setattr(gate, "_mount_id", lambda _: "82")
    with pytest.raises(gate.CoordinationBlocked, match="unavailable"):
        gate._require_local_mount(0)


def test_local_mount_streams_large_tables_and_stops_at_requested_id(monkeypatch):
    consumed = 0

    class MountStream:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def __iter__(self):
            nonlocal consumed
            for number in range(1, 10_002):
                consumed += 1
                row = f"{number} 1 8:48 / /fixture/{number} rw - ext4 /dev/fixture rw\n"
                yield row.encode("ascii") if binary else row
            pytest.fail("Mount lookup read beyond the requested record")

    def stream(path, mode="r", **_):
        nonlocal binary
        assert path == _MOUNTINFO
        binary = "b" in mode
        return MountStream()

    binary = False
    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", stream)
        patch.setattr(gate, "_mount_id", lambda _: "10001")
        assert gate._require_local_mount(0) == "10001"
    assert consumed == 10_001
