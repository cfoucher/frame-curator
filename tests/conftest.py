"""Shared pytest fixtures."""
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.const import DOMAIN, ROLE_PRIMARY
from custom_components.frame_curator.library_runtime import LibraryRuntime
from custom_components.frame_curator.replica import ensure_replica_schema
from custom_components.frame_curator.roles import LIBRARY_RUNTIME_KEY
from custom_components.frame_curator.share_client import ShareClient
from custom_components.frame_curator.sync import LibrarySync


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "no_library: do not pre-load a stand-in library runtime for frame setup",
    )


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable loading of custom integrations in every test."""
    yield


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
