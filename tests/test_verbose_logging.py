"""The integration only raises its log level when ``diagnostics_verbose`` is on."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import custom_components.frame_curator as api_init
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.log_safety import artwork_source_for_log, install_credential_log_filters
from tests.ha_helpers import MockConfigEntry


@pytest.mark.parametrize(("source", "description"), [
    ("https://render.example/images/art.jpg;sig=secret?token=secret#fragment",
     "https://render.example/art.jpg"),
    ("https://render.example/signed/private-value", "https://render.example/"),
    (r"C:\images\art.jpg", "art.jpg"),
    (r"\\server\share\art.jpg", "art.jpg"),
])
def test_artwork_source_for_log_keeps_only_safe_source_parts(source, description):
    assert artwork_source_for_log(source) == description


def test_artwork_source_for_log_bounds_the_filename():
    description = artwork_source_for_log(f"https://render.example/{'a' * 200}.jpg")
    assert len(description.removeprefix("https://render.example/")) <= 80
    assert description.endswith(".jpg")


_NAMES = (
    "custom_components.frame_curator",
    "custom_components.frame_curator.bridge",
    "custom_components.frame_curator.config_flow",
    "custom_components.frame_curator.api",
    "frame_curator",
    "samsungtvws",
)
_PARENT = "custom_components.frame_curator"


@pytest.fixture
def levels():
    """Start from HA's ``log_level: warning`` for the integration; put levels back after."""
    before = {name: logging.getLogger(name).level for name in _NAMES}
    for name in _NAMES:
        logging.getLogger(name).setLevel(logging.NOTSET)
    logging.getLogger(_PARENT).setLevel(logging.WARNING)
    api_init._VERBOSE_ENTRIES.clear()
    api_init._SAVED_LEVELS.clear()
    yield
    for name, level in before.items():
        logging.getLogger(name).setLevel(level)
    api_init._VERBOSE_ENTRIES.clear()
    api_init._SAVED_LEVELS.clear()


def _client():
    client = MagicMock()
    client.token = None
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock()
    client.async_disconnect = AsyncMock()
    return client


def _patches(hass, tmp_path):
    return (
        patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))),
        patch("custom_components.frame_curator.api.SamsungFrameClient", return_value=_client()),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
        patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)),
        patch("custom_components.frame_curator.frame_runtime.FrameRuntime.attach_poll", MagicMock()),
    )


def _effective():
    return {name: logging.getLogger(name).getEffectiveLevel() for name in _NAMES[:4]}


async def test_frame_setup_without_the_option_keeps_the_configured_level(hass, tmp_path, levels):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options={})
    entry.add_to_hass(hass)
    p1, p2, p3, p4, p5 = _patches(hass, tmp_path)
    with p1, p2, p3, p4, p5:
        assert await api_init.async_setup_entry(hass, entry)
        assert _effective() == dict.fromkeys(_NAMES[:4], logging.WARNING)
        assert logging.getLogger(_PARENT).level == logging.WARNING
        assert await api_init.async_unload_entry(hass, entry)


async def test_verbose_option_raises_the_level_and_turning_it_off_restores_it(hass, tmp_path, levels):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options={"diagnostics_verbose": True})
    entry.add_to_hass(hass)
    p1, p2, p3, p4, p5 = _patches(hass, tmp_path)
    with p1, p2, p3, p4, p5:
        assert await api_init.async_setup_entry(hass, entry)
        assert _effective() == dict.fromkeys(_NAMES[:4], logging.DEBUG)

        hass.config_entries.async_update_entry(entry, options={"diagnostics_verbose": False})
        await api_init.async_update_options(hass, entry)
        await hass.async_block_till_done()
        assert _effective() == dict.fromkeys(_NAMES[:4], logging.WARNING)
        assert logging.getLogger(_PARENT).level == logging.WARNING

        hass.config_entries.async_update_entry(entry, options={"diagnostics_verbose": True})
        await api_init.async_update_options(hass, entry)
        await hass.async_block_till_done()
        assert logging.getLogger(_PARENT).getEffectiveLevel() == logging.DEBUG

        assert await api_init.async_unload_entry(hass, entry)
        assert logging.getLogger(_PARENT).level == logging.WARNING


async def test_verbose_stays_on_while_another_frame_still_wants_it(hass, tmp_path, levels):
    loud = MockConfigEntry(domain=DOMAIN, data={"host": "a.local"}, options={"diagnostics_verbose": True})
    quiet = MockConfigEntry(domain=DOMAIN, data={"host": "b.local"}, options={})
    loud.add_to_hass(hass)
    quiet.add_to_hass(hass)
    p1, p2, p3, p4, p5 = _patches(hass, tmp_path)
    with p1, p2, p3, p4, p5:
        assert await api_init.async_setup_entry(hass, loud)
        assert await api_init.async_setup_entry(hass, quiet)
        assert logging.getLogger(_PARENT).getEffectiveLevel() == logging.DEBUG
        assert await api_init.async_unload_entry(hass, quiet)
        assert logging.getLogger(_PARENT).getEffectiveLevel() == logging.DEBUG
        assert await api_init.async_unload_entry(hass, loud)
        assert logging.getLogger(_PARENT).level == logging.WARNING


def test_token_logger_stays_clamped_without_the_option(levels):
    api_init._install_log_safety()
    assert logging.getLogger("samsungtvws.connection").getEffectiveLevel() >= logging.WARNING


def test_credential_logging_is_redacted_in_a_late_module(caplog):
    with patch.object(logging.Logger.manager, "loggerDict", {}):
        install_credential_log_filters()
        logger = logging.getLogger("custom_components.frame_curator.primary_writer")
        logger.warning("authorization: fixture-value")
        logger.warning("writer ready")
    assert caplog.messages == ["[Credential-bearing TV log payload redacted]", "writer ready"]


async def test_failed_frame_setup_restores_the_level(hass, tmp_path, levels):
    """Setup that raises never reaches unload, so it must turn verbose off itself."""
    from homeassistant.exceptions import ConfigEntryNotReady

    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options={"diagnostics_verbose": True})
    entry.add_to_hass(hass)
    client = _client()
    client.async_initialize_database = AsyncMock(side_effect=OSError("disk"))
    p1, _p2, p3, p4, p5 = _patches(hass, tmp_path)
    with p1, patch("custom_components.frame_curator.api.SamsungFrameClient", return_value=client), p3, p4, p5:
        with pytest.raises(ConfigEntryNotReady):
            await api_init.async_setup_entry(hass, entry)
    assert logging.getLogger(_PARENT).level == logging.WARNING
    assert entry.entry_id not in api_init._VERBOSE_ENTRIES


async def test_frame_setup_returning_false_restores_the_level(hass, levels):
    """Setup that returns False is never unloaded either: verbose must go off."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options={"diagnostics_verbose": True})
    entry.add_to_hass(hass)

    async def _verbose_then_fail(_hass, failed_entry):
        api_init._set_verbose_logging(failed_entry.entry_id, True)
        assert logging.getLogger(_PARENT).getEffectiveLevel() == logging.DEBUG
        return False

    with patch.object(api_init, "_async_setup_frame", side_effect=_verbose_then_fail):
        assert await api_init.async_setup_entry(hass, entry) is False
    assert logging.getLogger(_PARENT).level == logging.WARNING
    assert entry.entry_id not in api_init._VERBOSE_ENTRIES
