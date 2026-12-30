"""Shared pytest fixtures."""
import ipaddress
import socket
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.const import DOMAIN, ROLE_PRIMARY
from custom_components.frame_curator.library_runtime import LibraryRuntime
from custom_components.frame_curator.replica import ensure_replica_schema
from custom_components.frame_curator.roles import LIBRARY_RUNTIME_KEY
from custom_components.frame_curator.share_client import ShareClient
from custom_components.frame_curator.sync import LibrarySync

pytest_plugins = ["tests.ha_fixtures"]

# Temporary, exact case list from the full run after the Library setup guard.
_STRICT_MODE_SKIP_REASON = "Strict mode retired: resolved in a later task"
_STRICT_MODE_SKIPS = frozenset(Path(__file__).with_name("strict_mode_skips.txt").read_text().splitlines())

_ALLOWED_SKIPS = {
    *((nodeid, f"Skipped: {_STRICT_MODE_SKIP_REASON}") for nodeid in _STRICT_MODE_SKIPS),
    (
        "tests/test_restart_fence.py::test_restart_child",
        "Skipped: invoked by a restart fixture in a fresh Python process",
    ),
    # Each compatibility cleanup removes its own entry when it adds a refusal.
    *(
        (
            f"tests/test_stored_format.py::test_older_format_is_refused[{format_name}]",
            "Skipped: The corresponding cleanup piece must add the refusal",
        )
        for format_name in (
            "library-db-missing-current-columns",
        )
    ),
}


def pytest_addoption(parser):
    parser.addoption("--strict-skips", action="store_true", help="Fail on skips outside the CI allow-list.")


def pytest_collection_modifyitems(items):
    for item in items:
        if item.nodeid in _STRICT_MODE_SKIPS:
            item.add_marker(pytest.mark.skip(reason=_STRICT_MODE_SKIP_REASON))


def pytest_sessionfinish(session, exitstatus):
    """Fail CI for unexpected skips, including reports from xdist workers."""
    if not session.config.getoption("--strict-skips"):
        return
    terminal = session.config.pluginmanager.get_plugin("terminalreporter")
    if terminal is None:
        raise pytest.UsageError("--strict-skips requires the pytest terminal reporter")
    for report in terminal.stats.get("skipped", ()):
        details = report.longrepr
        reason = details[2] if isinstance(details, tuple) else str(details)
        if (report.nodeid, reason) not in _ALLOWED_SKIPS:
            terminal.write_line(f"Unexpected skip: {report.nodeid} ({reason})", red=True)
            if exitstatus == pytest.ExitCode.OK:
                session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "no_library: do not pre-load a stand-in library runtime for frame setup",
    )


@pytest.fixture(autouse=True)
def no_external_dns(monkeypatch):
    """Reject DNS before an unmocked client can send a query."""
    getaddrinfo = socket.getaddrinfo

    def numeric_host(host):
        if host == "localhost":
            return "127.0.0.1"
        if host is not None:
            try:
                ipaddress.ip_address(host)
            except ValueError as err:
                raise RuntimeError(f"External DNS is disabled in tests: {host!r}") from err
        return host

    def resolve(host, port, family=0, type=0, proto=0, flags=0):
        return getaddrinfo(numeric_host(host), port, family, type, proto, flags | socket.AI_NUMERICHOST)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "gethostbyname", numeric_host)
    monkeypatch.setattr(socket, "gethostbyname_ex", lambda host: (host, [], [numeric_host(host)]))


@pytest.fixture(autouse=True)
def no_real_ssdp():
    """No test sends a real SSDP M-SEARCH: the TV scan's network seam fails fast.

    The one test of the sender itself calls the original on a fake datagram
    endpoint (pytest-socket blocks real sockets), so no packet is sent.
    """
    with patch(
        "custom_components.frame_curator.discovery._async_send_msearch",
        AsyncMock(side_effect=RuntimeError("SSDP is disabled in tests")),
    ):
        yield


@pytest.fixture(autouse=True)
def library_loaded(request):
    """Frames require a loaded library entry; give hass tests a stand-in.

    Frame tests that predate the library entry set frames up directly. A
    stand-in runtime in ``hass.data`` lets them keep doing that. Tests about
    the library itself opt out with ``@pytest.mark.no_library``.
    """
    if "hass" not in request.fixturenames or request.node.get_closest_marker("no_library"):
        yield None
        return
    hass = request.getfixturevalue("hass")
    # Its own directory: tests that list their tmp_path must not see these.
    tmp_path = request.getfixturevalue("tmp_path_factory").mktemp("stand_in_library")
    replica_path = str(tmp_path / "library_replica.db")
    with closing(sqlite3.connect(replica_path)) as conn, conn:
        ensure_replica_schema(conn)
    # Spec'd, so frames cannot lean on attributes the real runtime lacks.
    runtime = MagicMock(spec=LibraryRuntime, name="library_runtime")
    runtime.role = ROLE_PRIMARY
    runtime.replica_path = replica_path
    runtime.cache = FrameCache(tmp_path / "frame_cache")
    runtime.sync = MagicMock(spec=LibrarySync)
    runtime.primary = None
    runtime.client = MagicMock(spec=ShareClient)
    runtime.frames = {}
    runtime.saved_rotations = None  # no saved list: frames see an empty one
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = runtime
    yield runtime
