"""2.1.5: upload_art with a bare file name uses the configured library folder.

2.1.4 resolved a bare name against the hard-coded /media/frame/library, so on
a library whose folder is elsewhere (the user's /media/FrameArt/library) the
file was not found. A primary resolves it against its library_dir; a client,
which has no library folder, against its frame cache (where it serves library
files from, under their library names).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.samsung_frame_art_director import _async_read_image_bytes
from custom_components.samsung_frame_art_director.const import (
    CONF_KIND,
    CONF_LIBRARY_DIR,
    CONF_ROLE,
    DOMAIN,
    KIND_LIBRARY,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from custom_components.samsung_frame_art_director.file_access import (
    UnsafeLocalPathError,
    resolve_upload_source,
)
from custom_components.samsung_frame_art_director.roles import LIBRARY_RUNTIME_KEY


@pytest.fixture
def config(hass, tmp_path):
    root = tmp_path / "config"
    root.mkdir()
    hass.config.config_dir = str(root)
    return root


def _primary(hass, library_dir: Path) -> None:
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = SimpleNamespace(
        role=ROLE_PRIMARY,
        primary=SimpleNamespace(library_dir=str(library_dir)),
        cache=SimpleNamespace(root=library_dir.parent / "frameart_cache"),
    )


def _client(hass, cache_root: Path) -> None:
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = SimpleNamespace(
        role=ROLE_CLIENT, primary=None, cache=SimpleNamespace(root=cache_root)
    )


async def test_a_bare_name_resolves_in_a_non_default_library_dir(hass, config):
    library = config / "FrameArt" / "library"
    library.mkdir(parents=True)
    (library / "calm.png").write_bytes(b"PNG")
    _primary(hass, library)
    assert resolve_upload_source(hass, "calm.png") == (library / "calm.png").resolve()
    assert await _async_read_image_bytes(hass, "calm.png") == b"PNG"
    # A relative path stays relative to the library folder.
    (library / "sub").mkdir()
    (library / "sub" / "x.jpg").write_bytes(b"X")
    assert await _async_read_image_bytes(hass, "sub/x.jpg") == b"X"


async def test_the_library_entry_options_are_used_before_the_library_loads(hass, config):
    library = config / "Elsewhere"
    library.mkdir()
    MockConfigEntry(
        domain=DOMAIN,
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY},
        options={CONF_LIBRARY_DIR: str(library)},
    ).add_to_hass(hass)
    assert resolve_upload_source(hass, "a.jpg") == (library / "a.jpg").resolve()


async def test_absolute_paths_and_aliases_still_work(hass, config):
    library = config / "FrameArt" / "library"
    library.mkdir(parents=True)
    _primary(hass, library)
    other = config / "other.jpg"
    other.write_bytes(b"O")
    assert resolve_upload_source(hass, str(other)) == other.resolve()
    assert resolve_upload_source(hass, "/config/other.jpg") == other.resolve()
    assert await _async_read_image_bytes(hass, str(other)) == b"O"


async def test_traversal_out_of_the_allowed_roots_is_still_rejected(hass, config):
    library = config / "FrameArt" / "library"
    library.mkdir(parents=True)
    _primary(hass, library)
    with pytest.raises(UnsafeLocalPathError):
        resolve_upload_source(hass, "../../../../../../etc/passwd")
    with pytest.raises(ServiceValidationError, match="outside the allowed"):
        await _async_read_image_bytes(hass, "../../../../../../etc/passwd")
    with pytest.raises(UnsafeLocalPathError):
        resolve_upload_source(hass, "/etc/passwd")


async def test_a_client_resolves_a_bare_name_in_its_frame_cache(hass, config):
    cache = config / "frameart_cache"
    cache.mkdir()
    (cache / "cottage.png").write_bytes(b"C")
    _client(hass, cache)
    MockConfigEntry(domain=DOMAIN, data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_CLIENT}).add_to_hass(hass)
    assert resolve_upload_source(hass, "cottage.png") == (cache / "cottage.png").resolve()
    assert await _async_read_image_bytes(hass, "cottage.png") == b"C"
    # A name this client has not cached: a clear error, not a path guess.
    with pytest.raises(ServiceValidationError, match="not in this client's frame cache"):
        await _async_read_image_bytes(hass, "missing.png")
