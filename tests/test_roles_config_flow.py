"""Config flow, options flow and role rules for the library and frame entries."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError

from custom_components.frame_curator import async_setup, async_setup_entry
from custom_components.frame_curator.const import (
    CONF_CLIENT_KEYS,
    CONF_INTERNAL_KEY,
    CONF_KIND,
    CONF_ROLE,
    CONF_SOURCE_KEY,
    CONF_SOURCE_URL,
    DOMAIN,
    KIND_FRAME,
    KIND_LIBRARY,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.curator import ContentCurator
from custom_components.frame_curator.enrolled_frames import FRAME_RUNTIME_OPTION
from custom_components.frame_curator.library_runtime import loopback_url
from custom_components.frame_curator.primary_writer import ENROLLMENT_OPTION
from custom_components.frame_curator.share_auth import (
    LastSeen,
    keys_from_options,
    keys_to_options,
    new_key,
    verify,
)
from tests.ha_helpers import MockConfigEntry

SHARE = "/api/frame_curator/share/library"
_SETUP = "custom_components.frame_curator.async_setup_entry"


def _library_entry(role=ROLE_PRIMARY, options=None, data=None) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        title="Frame Curator library",
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: role, **(data or {})},
        options=options or {},
    )


async def _start_user_flow(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_menu_offers_library_and_frame(hass):
    result = await _start_user_flow(hass)
    assert result["type"] == FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == ["library", "frame"]


async def test_frame_requires_library(hass):
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "frame"}
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "library_required"

    discovered = SimpleNamespace(host="1.2.3.4", properties={})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=discovered
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "library_required"


async def test_frame_branch_reaches_pairing_with_library(hass):
    _library_entry().add_to_hass(hass)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "frame"}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "frame"


async def test_single_library_entry(hass):
    _library_entry().add_to_hass(hass)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "library"}
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_primary_creates_internal_key(hass):
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "library"}
    )
    assert result["type"] == FlowResultType.MENU
    assert result["step_id"] == "library_role"
    assert result["menu_options"] == ["library_primary", "library_client"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "library_primary"}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "library_primary"
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "library_dir": "/media/FrameArt/library",
                "inbox_dir": "/media/FrameArt/inbox",
                "ai_provider": "none",
            },
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == "library"
    assert entry.version == 4
    assert entry.data[CONF_KIND] == KIND_LIBRARY
    assert entry.data[CONF_ROLE] == ROLE_PRIMARY
    secret = entry.data[CONF_INTERNAL_KEY]
    assert entry.options["library_dir"] == "/media/FrameArt/library"
    keys = keys_from_options(entry.options)
    assert len(keys) == 1
    assert keys[0].internal is True
    assert keys[0].name == "This Home Assistant"
    assert keys[0].digest == hashlib.sha256(secret.encode()).hexdigest()
    assert secret not in str(entry.options)
    assert verify(f"Bearer {secret}", keys) == keys[0]


@pytest.mark.parametrize("relation", ["same", "symlink", "inbox_in_library", "library_in_inbox"])
@pytest.mark.parametrize("flow", ["setup", "options"])
async def test_library_flows_reject_overlapping_folders(hass, tmp_path, relation, flow):
    library = tmp_path / "library"
    library.mkdir()
    inbox = library
    if relation == "symlink":
        inbox = tmp_path / "inbox"
        inbox.symlink_to(library, target_is_directory=True)
    elif relation == "inbox_in_library":
        inbox = library / "inbox"
    elif relation == "library_in_inbox":
        inbox = tmp_path

    if flow == "setup":
        manager = hass.config_entries.flow
        result = await _start_user_flow(hass)
        result = await manager.async_configure(result["flow_id"], {"next_step_id": "library"})
        step = "library_primary"
    else:
        entry = _library_entry(options={"library_dir": "/media/library", "inbox_dir": "/media/inbox"})
        entry.add_to_hass(hass)
        manager = hass.config_entries.options
        result = await manager.async_init(entry.entry_id)
        step = "folders"
    result = await manager.async_configure(result["flow_id"], {"next_step_id": step})
    data = {"library_dir": str(library), "inbox_dir": str(inbox)}
    if flow == "setup":
        data["ai_provider"] = "none"

    with patch(_SETUP, return_value=True):
        result = await manager.async_configure(result["flow_id"], data)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == step
    assert result["errors"] == {"inbox_dir": "overlapping_folders"}
    if flow == "options":
        assert entry.options["inbox_dir"] == "/media/inbox"


@pytest.mark.parametrize("nested", [False, True])
async def test_process_inbox_refuses_overlapping_folders(hass, tmp_path, nested):
    hass.config.config_dir = str(tmp_path)
    library = tmp_path / "library"
    library.mkdir()
    inbox = library / "inbox" if nested else library
    inbox.mkdir(exist_ok=True)
    entry = SimpleNamespace(options={"library_dir": str(library), "inbox_dir": str(inbox), "ai_provider": "none"})
    client = SimpleNamespace(async_get_reserved_local_art_names=AsyncMock(return_value=set()))
    curator = ContentCurator(hass, entry, client)

    result = await curator.async_process_inbox()

    assert "must not overlap" in result.get("error", "")
    assert result["skipped"] == 0
    assert result["count"] == 0


async def test_client_validates_source(hass, aioclient_mock):
    url = "https://primary.example"
    aioclient_mock.get(url + SHARE, status=401)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "library"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "library_client"}
    )
    assert result["step_id"] == "library_client"
    assert result["description_placeholders"] == {
        "example_url": "https://frameart.example.com"
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SOURCE_URL: url, CONF_SOURCE_KEY: "WRONG"}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert aioclient_mock.mock_calls[-1][3]["Authorization"] == "Bearer WRONG"

    aioclient_mock.clear_requests()
    aioclient_mock.get(url + SHARE, status=503)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SOURCE_URL: url, CONF_SOURCE_KEY: "KEY"}
    )
    assert result["errors"] == {"base": "cannot_reach_source"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        url + SHARE,
        json={"epoch": "e", "revision": 0, "full": True, "rows": [], "deleted": []},
    )
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SOURCE_URL: url + "/", CONF_SOURCE_KEY: "KEY"}
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.data == {CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_CLIENT}
    assert entry.options[CONF_SOURCE_URL] == url
    assert entry.options[CONF_SOURCE_KEY] == "KEY"
    assert entry.options["cache_cap_gb"] == 4
    assert entry.options["sync_interval_min"] == 15


async def test_client_rejects_non_http_url(hass):
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "library"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "library_client"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SOURCE_URL: "file:///etc/passwd", CONF_SOURCE_KEY: "K"}
    )
    assert result["errors"] == {"base": "invalid_url"}


@pytest.mark.parametrize("host", ["primary.example", "8.8.8.8", "[2001:4860::8888]", "134744072"])
@pytest.mark.parametrize("options", [False, True])
async def test_client_forms_refuse_public_http_before_sending_a_key(hass, aioclient_mock, host, options):
    url = f"http://{host}"
    aioclient_mock.get(url + SHARE, status=401)
    if options:
        entry = _library_entry(ROLE_CLIENT)
        entry.add_to_hass(hass)
        result = await hass.config_entries.options.async_init(entry.entry_id)
        flow = hass.config_entries.options
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "source"})
    else:
        result = await _start_user_flow(hass)
        flow = hass.config_entries.flow
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "library"})
        result = await flow.async_configure(result["flow_id"], {"next_step_id": "library_client"})
    result = await flow.async_configure(
        result["flow_id"], {CONF_SOURCE_URL: url, CONF_SOURCE_KEY: "KEY"}
    )
    assert result["errors"] == {"base": "source_requires_https"}
    assert aioclient_mock.call_count == 0


async def test_client_can_rotate_key_for_unchanged_public_http_source(hass, aioclient_mock):
    url = "http://legacy.example:8123"
    entry = _library_entry(
        ROLE_CLIENT, options={CONF_SOURCE_URL: url, CONF_SOURCE_KEY: "OLD"}
    )
    entry.add_to_hass(hass)
    aioclient_mock.get(
        url + SHARE, json={"epoch": "e", "revision": 0, "full": True, "rows": [], "deleted": []}
    )
    flow = hass.config_entries.options
    result = await flow.async_init(entry.entry_id)
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "source"})
    result = await flow.async_configure(
        result["flow_id"], {CONF_SOURCE_URL: f" {url}/ ", CONF_SOURCE_KEY: "NEW"}
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SOURCE_URL] == url
    assert entry.options[CONF_SOURCE_KEY] == "NEW"
    assert aioclient_mock.mock_calls[-1][3]["Authorization"] == "Bearer NEW"


@pytest.mark.parametrize("host", [
    "primary.local", "PRIMARY.LOCAL.", "127.0.0.1", "10.0.0.2",
    "169.254.1.2", "[::1]", "[fd00::2]", "[fe80::2]",
    "homeassistant.lan:8123", "nas:8123", "ha.home.arpa", "ha.internal",
    "ha.localdomain", "localhost", "primary", "100.64.0.1", "100.127.255.254",
])
async def test_client_allows_http_to_local_sources(hass, aioclient_mock, host):
    url = f"http://{host}"
    aioclient_mock.get(url + SHARE, status=401)
    result = await _start_user_flow(hass)
    flow = hass.config_entries.flow
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "library"})
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "library_client"})
    result = await flow.async_configure(
        result["flow_id"], {CONF_SOURCE_URL: url, CONF_SOURCE_KEY: "KEY"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert aioclient_mock.call_count == 1


def _primary_with_keys(*extra):
    secret, internal = new_key("This Home Assistant", internal=True)
    entry = _library_entry(
        options={CONF_CLIENT_KEYS: keys_to_options([internal, *extra])},
        data={CONF_INTERNAL_KEY: secret},
    )
    return entry, secret, internal


async def test_options_add_key_shows_secret_once(hass):
    entry, _, internal = _primary_with_keys()
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == FlowResultType.MENU
    assert result["menu_options"] == [
        "ai",
        "folders",
        "cache",
        "client_keys_add",
        "client_keys_revoke",
        "recreate_internal_key",
        "notifications",
    ]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "client_keys_add"}
    )
    assert result["type"] == FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"name": "Parents"}
    )
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "client_keys_created"
    secret = result["description_placeholders"]["secret"]
    assert result["description_placeholders"]["name"] == "Parents"

    keys = keys_from_options(entry.options)
    assert [key.name for key in keys] == ["This Home Assistant", "Parents"]
    assert secret not in str(entry.options)
    assert secret not in str(entry.data)
    assert verify(f"Bearer {secret}", keys).name == "Parents"

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert [key.name for key in keys_from_options(entry.options)] == [
        "This Home Assistant",
        "Parents",
    ]

    # Reopening never shows the secret again.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert secret not in str(result)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "client_keys_revoke"}
    )
    assert secret not in str(result)


async def test_revoke_key_removes_digest(hass):
    _, parents = new_key("Parents")
    _, cousins = new_key("Cousins")
    entry, _, internal = _primary_with_keys(parents, cousins)
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "client_keys_revoke"}
    )
    assert result["type"] == FlowResultType.FORM
    # The internal key is never offered for revocation.
    selector = next(iter(result["data_schema"].schema.values()))
    offered = [option["value"] for option in selector.config["options"]]
    assert offered == [parents.key_id, cousins.key_id]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"keys": [parents.key_id]}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    remaining = keys_from_options(entry.options)
    assert [key.key_id for key in remaining] == [internal.key_id, cousins.key_id]
    assert parents.digest not in str(entry.options)


async def test_last_seen_remove(hass):
    last_seen = LastSeen(hass)
    await last_seen.async_load()
    last_seen.touch("abc")
    assert last_seen.get("abc") is not None
    last_seen.remove("abc")
    assert last_seen.get("abc") is None
    last_seen.remove("never-seen")


async def test_recreate_internal_key_replaces_digest(hass):
    entry, old_secret, internal = _primary_with_keys()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "recreate_internal_key"}
    )
    assert result["type"] == FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    new_secret = entry.data[CONF_INTERNAL_KEY]
    assert new_secret != old_secret
    keys = keys_from_options(entry.options)
    assert len(keys) == 1 and keys[0].internal
    assert verify(f"Bearer {old_secret}", keys) is None
    assert verify(f"Bearer {new_secret}", keys) == keys[0]


async def test_client_options_menu(hass, aioclient_mock):
    entry = _library_entry(
        role=ROLE_CLIENT,
        options={CONF_SOURCE_URL: "https://a.example", CONF_SOURCE_KEY: "OLD"},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["menu_options"] == ["source", "cache", "notifications"]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "cache"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"cache_cap_gb": 2, "sync_interval_min": 30}
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["cache_cap_gb"] == 2
    assert entry.options["sync_interval_min"] == 30
    assert entry.options[CONF_SOURCE_KEY] == "OLD"

    aioclient_mock.get("https://b.example" + SHARE, status=403)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "source"}
    )
    assert result["step_id"] == "source"
    assert result["description_placeholders"] == {
        "example_url": "https://frameart.example.com"
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SOURCE_URL: "https://b.example", CONF_SOURCE_KEY: "NEW"}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.options[CONF_SOURCE_KEY] == "OLD"


async def test_primary_can_change_its_cache_cap(hass):
    entry = _library_entry(role=ROLE_PRIMARY)
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "cache" in result["menu_options"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "cache"},
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"cache_cap_gb": 2, "sync_interval_min": 30},
    )
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert entry.options["cache_cap_gb"] == 2


@pytest.mark.parametrize("frames_enabled", [False, True])
async def test_enrolled_primary_offers_cache_only_with_frame_runtime(hass, frames_enabled):
    entry = _library_entry(
        role=ROLE_PRIMARY,
        options={ENROLLMENT_OPTION: {}, FRAME_RUNTIME_OPTION: frames_enabled},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert ("cache" in result["menu_options"]) == frames_enabled


def _field_names(schema) -> set[str]:
    """Every field name in a form schema, including those inside sections."""
    names: set[str] = set()
    for marker, value in schema.schema.items():
        inner = getattr(value, "schema", None)
        if inner is not None and hasattr(inner, "schema"):
            names |= _field_names(inner)
        else:
            names.add(str(marker))
    return names


async def test_frame_options_drop_moved_fields(hass):
    frame = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "h"})
    frame.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(frame.entry_id)
    assert result["type"] == FlowResultType.FORM
    fields = _field_names(result["data_schema"])
    for moved in (
        "ai_provider",
        "gemini_api_key",
        "inbox_dir",
        "library_dir",
        "cleanup_max_items",
        "cleanup_dry_run",
    ):
        assert moved not in fields, moved
    assert "resize_mode" in fields
    assert "mac_address" in fields


@pytest.mark.no_library
async def test_frame_not_ready_without_library(hass):
    frame = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "h"})
    frame.add_to_hass(hass)
    with pytest.raises(ConfigEntryNotReady, match="library entry not loaded"):
        await async_setup_entry(hass, frame)


async def test_curator_reads_library_ai_options(hass):
    library = _library_entry(
        options={
            "ai_provider": "openai",
            "openai_api_key": "LIBRARY-KEY",
            "openai_model": "lib-model",
            "library_dir": "/media/lib",
            "inbox_dir": "/media/in",
        }
    )
    library.add_to_hass(hass)
    frame = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        data={CONF_KIND: KIND_FRAME, "host": "h"},
        options={
            "ai_provider": "gemini",
            "gemini_api_key": "FRAME-KEY",
            "library_dir": "/media/frame-lib",
        },
    )
    frame.add_to_hass(hass)

    curator = ContentCurator(hass, frame, MagicMock())
    spec, api_key, model = curator._configured_provider()
    assert spec.key == "openai"
    assert api_key == "LIBRARY-KEY"
    assert model == "lib-model"
    assert curator._library_dir == "/media/lib"
    assert curator._inbox_dir == "/media/in"


async def test_curator_falls_back_to_frame_options_without_library(hass):
    frame = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "h"},
        options={"ai_provider": "gemini", "gemini_api_key": "FRAME-KEY", "inbox_dir": "/media/x"},
    )
    frame.add_to_hass(hass)
    curator = ContentCurator(hass, frame, MagicMock())
    assert curator._configured_provider()[1] == "FRAME-KEY"
    assert curator._inbox_dir == "/media/x"


@pytest.mark.parametrize(
    "service", ["process_inbox", "tag_untagged", "sync_library", "purge_database"]
)
async def test_primary_only_services_rejected_on_client(hass, service):
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    _library_entry(role=ROLE_CLIENT).add_to_hass(hass)
    client = MagicMock()
    client.async_purge_database = AsyncMock()
    frame = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "h"})
    frame.add_to_hass(hass)
    frame.runtime_data = SimpleNamespace(client=client)

    with pytest.raises(ServiceValidationError, match="Only available on the library primary"):
        await hass.services.async_call(DOMAIN, service, {}, blocking=True)
    client.async_purge_database.assert_not_awaited()


async def test_frame_targets_exclude_the_library_entry(hass):
    from custom_components.frame_curator.targets import loaded_frame_targets

    library = _library_entry()
    library.add_to_hass(hass)
    library.runtime_data = MagicMock(name="library_runtime")
    frame = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "h"})
    frame.add_to_hass(hass)
    frame.runtime_data = SimpleNamespace(client=MagicMock())
    assert [target.entry for target in loaded_frame_targets(hass)] == [frame]


async def test_reconfigure_library_points_to_options(hass):
    library = _library_entry()
    library.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": library.entry_id},
    )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "use_library_options"


async def test_loopback_url_from_api_config(hass):
    hass.config.api = None
    assert loopback_url(hass) == "http://127.0.0.1:8123"
    hass.config.api = SimpleNamespace(use_ssl=False, port=8124)
    assert loopback_url(hass) == "http://127.0.0.1:8124"
    hass.config.api = SimpleNamespace(use_ssl=True, port=8443)
    assert loopback_url(hass) == "https://127.0.0.1:8443"
