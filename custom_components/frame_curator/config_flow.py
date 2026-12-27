"""Config flow for Frame Curator (bridge-based pairing)."""

from __future__ import annotations

import logging
import os
from functools import partial
from ipaddress import IPv6Address, ip_address, ip_network
from socket import inet_aton
from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)
from homeassistant.util import dt as dt_util

from . import adoption
from .alert_sender import ALERT_SENDER_KEY, quiet_hours
from .bridge import async_encrypted_start_pairing, async_encrypted_try_pin, async_probe_device_info, async_try_connect
from .const import (
    AI_PROVIDER_ANTHROPIC,
    AI_PROVIDER_GEMINI,
    AI_PROVIDER_NONE,
    AI_PROVIDER_OPENAI,
    CONF_ADOPT_FRAME_DB,
    CONF_ADOPT_LEGACY_LIBRARY,
    CONF_ADOPTED_FRAME_ID,
    CONF_ADOPTED_FROM,
    CONF_ADOPTED_ROWS,
    CONF_AI_MODEL,
    CONF_AI_PROVIDER,
    CONF_ANTHROPIC_API_KEY,
    CONF_ANTHROPIC_MODEL,
    CONF_CACHE_CAP_GB,
    CONF_CLIENT_KEYS,
    CONF_DUID,
    CONF_ENABLE_ART_SETTINGS,
    CONF_FOCUS_BACKFILL,
    CONF_GEMINI_API_KEY,
    CONF_GEMINI_MODEL,
    CONF_INBOX_COORDINATION_DIR,
    CONF_INBOX_DIR,
    CONF_INTERNAL_KEY,
    CONF_IP_CONTROL_PORT,
    CONF_IP_CONTROL_TOKEN,
    CONF_KIND,
    CONF_LIBRARY_DIR,
    CONF_NOTIFY_ACTIONS,
    CONF_NOTIFY_PHOTO_TAGS,
    CONF_NOTIFY_PHOTOS,
    CONF_NOTIFY_QUIET_END,
    CONF_NOTIFY_QUIET_HOURS,
    CONF_NOTIFY_QUIET_START,
    CONF_NOTIFY_TV_FAULTS,
    CONF_OPENAI_API_KEY,
    CONF_OPENAI_MODEL,
    CONF_RESIZE_MODE,
    CONF_ROLE,
    CONF_SOURCE_KEY,
    CONF_SOURCE_URL,
    CONF_SYNC_INTERVAL,
    DATA_REAUTH_CONNECTION,
    DB_DIR,
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_CACHE_CAP_GB,
    DEFAULT_ENABLE_ART_SETTINGS,
    DEFAULT_FOCUS_BACKFILL,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_INBOX_DIR,
    DEFAULT_LIBRARY_DIR,
    DEFAULT_OPENAI_MODEL,
    DEFAULT_RESIZE_MODE,
    DEFAULT_SYNC_INTERVAL_MIN,
    DOMAIN,
    ENCRYPTED_WEBSOCKET_PORT,
    INTERNAL_KEY_NAME,
    KIND_FRAME,
    KIND_LIBRARY,
    LEGACY_DB_DIR,
    LEGACY_DOMAIN,
    LIBRARY_UNIQUE_ID,
    REAUTH_CONNECTION_IP_CONTROL,
    RESIZE_MODE_BLUR,
    RESIZE_MODE_CROP,
    RESIZE_MODE_FIT,
    RESIZE_MODE_SMART,
    RESULT_AUTH_MISSING,
    RESULT_CANNOT_CONNECT,
    RESULT_INVALID_PIN,
    RESULT_NOT_SUPPORTED,
    RESULT_SUCCESS,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from .discovery import FoundTV, async_scan_tvs, ssdp_info_host, unconfigured
from .file_access import library_folders_overlap
from .ip_control import (
    IPControlAuthError,
    IPControlProtocolError,
    IPControlTransportError,
    IPControlUnavailableError,
)
from .ip_control_pairing import async_pair_ip_control
from .library_runtime import async_library_tags
from .photo_tags import clean_selection
from .roles import entry_kind, frame_entries, library_entry
from .share_auth import ClientKey, keys_from_options, keys_to_options, new_key
from .share_client import ShareClient, SourceError

_LOGGER = logging.getLogger(__name__)

LIBRARY_TITLE = "Frame Curator library"

DATA_SCHEMA = vol.Schema({vol.Required(CONF_HOST): str, vol.Optional(CONF_NAME, default="Samsung Frame"): str})


NOT_A_FRAME_SUFFIX = " — not a Frame"


def _tv_label(tv: FoundTV) -> str:
    """``"<name> (<model>, <host>)"``, or ``"<name> (<host>)"`` when the model is unknown.

    A TV that reports it is not a Frame gets ``NOT_A_FRAME_SUFFIX``; one that
    does not say (older models) gets no suffix.
    """
    label = f"{tv.name} ({tv.model}, {tv.host})" if tv.model else f"{tv.name} ({tv.host})"
    return label + NOT_A_FRAME_SUFFIX if tv.is_frame is False else label


def _frame_rank(tv: FoundTV) -> int:
    """Frames first, then TVs that do not say, then TVs that are not Frames."""
    return {True: 0, None: 1, False: 2}[tv.is_frame]


def _frame_schema(found: list[FoundTV]) -> vol.Schema:
    """The Add a frame form: a dropdown of found TVs that also takes a typed host.

    With no TVs found the host is a plain text field. Nothing is hidden:
    non-Frames are listed last and labelled.
    """
    if not found:
        return DATA_SCHEMA
    ordered = sorted(found, key=_frame_rank)  # stable: keeps the scan's name order
    host = SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=tv.host, label=_tv_label(tv)) for tv in ordered],
            custom_value=True,
            mode=SelectSelectorMode.DROPDOWN,
        )
    )
    return vol.Schema({vol.Required(CONF_HOST): host, vol.Optional(CONF_NAME, default="Samsung Frame"): str})


def _normalize_host(raw: str) -> str:
    """Clean up user-entered host: trim, drop scheme/path, and a trailing port.

    Accepts things like " http://192.168.1.5:8002/ " and returns "192.168.1.5".
    Leaves bracketed IPv6 literals untouched.
    """
    host = (raw or "").strip()
    if "://" in host:
        host = host.split("://", 1)[1]
    # Drop any path component
    host = host.split("/", 1)[0]
    # Strip a trailing :port for hostnames/IPv4 (but not IPv6, which has many colons)
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host.strip()


# hassfest rejects URLs inside strings.json, so the example comes in as a placeholder.
SOURCE_URL_PLACEHOLDERS = {"example_url": "https://frameart.example.com"}

_PRIVATE_SOURCE_NETWORKS = tuple(
    ip_network(network)
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7", "100.64.0.0/10")
)
_LOCAL_SOURCE_SUFFIXES = (".local", ".lan", ".home.arpa", ".internal", ".localdomain")


def _normalize_source_url(raw: str, *, saved_url: str = "") -> tuple[str | None, str | None]:
    """Return the primary's base URL without a trailing slash, or a form error."""
    url = (raw or "").strip().rstrip("/")
    try:
        parts = urlsplit(url)
    except ValueError:
        return None, "invalid_url"
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host:
        return None, "invalid_url"
    if parts.username is not None or parts.password is not None:
        return None, "invalid_url"
    if (
        parts.scheme == "http"
        and url != saved_url.strip().rstrip("/")
        and not _is_local_source_host(host)
    ):
        return None, "source_requires_https"
    return url, None


def _is_local_source_host(host: str) -> bool:
    """Allow local IP literals and local host names without a DNS lookup."""
    name = host.removesuffix(".")
    try:
        address = ip_address(name)
    except ValueError:
        try:
            # The socket layer also accepts legacy numeric IPv4 spellings.
            address = ip_address(inet_aton(name))
        except OSError:
            return bool(name) and ("." not in name or name.endswith(_LOCAL_SOURCE_SUFFIXES))
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback or address.is_link_local or any(
        address in network for network in _PRIVATE_SOURCE_NETWORKS
    )


async def _async_validate_source(
    hass, raw_url: str, key: str, *, saved_url: str = ""
) -> tuple[str | None, str | None]:
    """Check a library source with one change-set request.

    Return ``(url, None)`` when the source answers, else ``(None, error)``.
    """
    url, error = _normalize_source_url(raw_url, saved_url=saved_url)
    if url is None:
        return None, error
    key = (key or "").strip()
    if not key:
        return None, "invalid_auth"
    client = ShareClient(async_get_clientsession(hass), url, key)
    try:
        await client.fetch_changes(None, None, None)
    except SourceError as err:
        if err.status in (401, 403):
            return None, "invalid_auth"
        return None, "cannot_reach_source"
    return url, None


def _ai_fields(opts) -> dict:
    """AI provider, keys and models; defaults from ``opts``."""
    selected_provider = opts.get(CONF_AI_PROVIDER, AI_PROVIDER_GEMINI)
    legacy_model = opts.get(CONF_AI_MODEL, "")

    def _model_default(provider: str, option: str, fallback: str) -> str:
        """Carry a legacy shared model into only its selected provider field."""
        return opts.get(
            option,
            legacy_model if selected_provider == provider and legacy_model else fallback,
        )

    return {
        vol.Optional(CONF_AI_PROVIDER, default=opts.get(CONF_AI_PROVIDER, AI_PROVIDER_GEMINI)): SelectSelector(
            SelectSelectorConfig(
                options=[
                    SelectOptionDict(value=AI_PROVIDER_NONE, label="Without AI (local import)"),
                    SelectOptionDict(value=AI_PROVIDER_GEMINI, label="Google Gemini"),
                    SelectOptionDict(value=AI_PROVIDER_OPENAI, label="OpenAI"),
                    SelectOptionDict(value=AI_PROVIDER_ANTHROPIC, label="Anthropic"),
                ],
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
        vol.Optional(CONF_GEMINI_API_KEY, default=opts.get(CONF_GEMINI_API_KEY, "")): _PASSWORD,
        vol.Optional(
            CONF_GEMINI_MODEL,
            default=_model_default(AI_PROVIDER_GEMINI, CONF_GEMINI_MODEL, DEFAULT_GEMINI_MODEL),
        ): _TEXT,
        vol.Optional(CONF_OPENAI_API_KEY, default=opts.get(CONF_OPENAI_API_KEY, "")): _PASSWORD,
        vol.Optional(
            CONF_OPENAI_MODEL,
            default=_model_default(AI_PROVIDER_OPENAI, CONF_OPENAI_MODEL, DEFAULT_OPENAI_MODEL),
        ): _TEXT,
        vol.Optional(CONF_ANTHROPIC_API_KEY, default=opts.get(CONF_ANTHROPIC_API_KEY, "")): _PASSWORD,
        vol.Optional(
            CONF_ANTHROPIC_MODEL,
            default=_model_default(AI_PROVIDER_ANTHROPIC, CONF_ANTHROPIC_MODEL, DEFAULT_ANTHROPIC_MODEL),
        ): _TEXT,
        vol.Optional(
            CONF_FOCUS_BACKFILL,
            default=opts.get(CONF_FOCUS_BACKFILL, DEFAULT_FOCUS_BACKFILL),
        ): BooleanSelector(),
    }


def _folder_fields(opts) -> dict:
    return {
        vol.Required(CONF_LIBRARY_DIR, default=opts.get(CONF_LIBRARY_DIR, DEFAULT_LIBRARY_DIR)): _TEXT,
        vol.Required(CONF_INBOX_DIR, default=opts.get(CONF_INBOX_DIR, DEFAULT_INBOX_DIR)): _TEXT,
    }


async def _async_folder_errors(hass, options) -> dict[str, str]:
    try:
        overlaps = await hass.async_add_executor_job(
            library_folders_overlap,
            options.get(CONF_LIBRARY_DIR) or DEFAULT_LIBRARY_DIR,
            options.get(CONF_INBOX_DIR) or DEFAULT_INBOX_DIR,
        )
    except (OSError, RuntimeError, ValueError):
        return {CONF_INBOX_DIR: "folders_unavailable"}
    return {CONF_INBOX_DIR: "overlapping_folders"} if overlaps else {}


def _source_fields(opts) -> dict:
    return {
        vol.Required(CONF_SOURCE_URL, default=opts.get(CONF_SOURCE_URL, "")): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        ),
        vol.Required(CONF_SOURCE_KEY, default=opts.get(CONF_SOURCE_KEY, "")): _PASSWORD,
    }


class SamsungFrameConfigFlow(config_entries.ConfigFlow, domain="frame_curator"):
    """Add the library (primary or client) or a frame (one TV)."""

    VERSION = 4
    # 4.2 (2.0.4): Image fit 'crop' users moved to 'smart' (migration.py).
    MINOR_VERSION = 2

    def __init__(self) -> None:
        self._host: str | None = None
        self._name: str | None = None
        self._port: int | None = None
        self._device_info: dict[str, Any] | None = None
        self._duid: str | None = None
        self._token: str | None = None
        self._encrypted_auth = None
        self._frame_data: dict[str, Any] = {}
        self._frame_candidates: list[adoption.LegacyFrameDb] = []
        self._found_tvs: list[FoundTV] | None = None

    def _legacy_entries_present(self) -> bool:
        """3.0 is a clean install: the 2.x entries (ignored ones too) must go first."""
        return bool(self.hass.config_entries.async_entries(LEGACY_DOMAIN))

    async def async_step_user(self, user_input: dict | None = None):
        """Ask whether to add the library or a frame."""
        if self._legacy_entries_present():
            return self.async_abort(reason="legacy_entries_present")
        return self.async_show_menu(step_id="user", menu_options=["library", "frame"])

    async def async_step_library(self, user_input: dict | None = None):
        """At most one library entry per Home Assistant."""
        if self._legacy_entries_present():
            return self.async_abort(reason="legacy_entries_present")
        await self.async_set_unique_id(LIBRARY_UNIQUE_ID)
        self._abort_if_unique_id_configured()
        return await self.async_step_library_role()

    async def async_step_library_role(self, user_input: dict | None = None):
        return self.async_show_menu(
            step_id="library_role", menu_options=["library_primary", "library_client"]
        )

    async def async_step_library_primary(self, user_input: dict | None = None):
        """The primary: library and inbox folders, AI tagging.

        3.0: when the 2.x library exists and this version's does not, offer to
        adopt it. The copy runs here, before the entry exists, so a failure
        leaves no half-adopted entry: the form comes back with ``adopt_failed``.
        """
        from .primary_writer import enrolled_writes_required

        if enrolled_writes_required(self.hass):
            return self.async_abort(reason="already_configured")
        src_dir = self.hass.config.path(LEGACY_DB_DIR)
        dst_dir = self.hass.config.path(DB_DIR)
        offer = await self.hass.async_add_executor_job(adoption.library_adoption_offered, src_dir, dst_dir)
        errors = await _async_folder_errors(self.hass, user_input) if user_input is not None else {}
        reason = ""
        if user_input is not None and not errors:
            options = dict(user_input)
            adopt = options.pop(CONF_ADOPT_LEGACY_LIBRARY, False)
            secret, internal = new_key(INTERNAL_KEY_NAME, internal=True)
            data = {CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY, CONF_INTERNAL_KEY: secret}
            if adopt and offer:
                try:
                    rows = await self.hass.async_add_executor_job(adoption.adopt_library, src_dir, dst_dir)
                except adoption.AdoptionError as err:
                    _LOGGER.warning("Could not adopt the old library data: %s", err)
                    errors = {"base": "adopt_failed"}
                    reason = str(err)
                else:
                    _LOGGER.info("Adopted the old library data from %s: %s", src_dir, rows)
                    data[CONF_ADOPTED_FROM] = src_dir
                    data[CONF_ADOPTED_ROWS] = rows
            if not errors:
                options[CONF_CLIENT_KEYS] = keys_to_options([internal])
                return self.async_create_entry(title=LIBRARY_TITLE, data=data, options=options)
        defaults = user_input or {}
        fields = {**_folder_fields(defaults), **_ai_fields(defaults)}
        if offer:
            fields[vol.Optional(CONF_ADOPT_LEGACY_LIBRARY, default=True)] = BooleanSelector()
        return self.async_show_form(
            step_id="library_primary",
            data_schema=vol.Schema(fields),
            errors=errors,
            description_placeholders={"reason": reason},
        )

    async def async_step_import(self, import_data: dict[str, Any]):
        """The primary library from a version 3 frame's settings (no user step)."""
        await self.async_set_unique_id(LIBRARY_UNIQUE_ID)
        self._abort_if_unique_id_configured()
        secret, internal = new_key(INTERNAL_KEY_NAME, internal=True)
        return self.async_create_entry(
            title=LIBRARY_TITLE,
            data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY, CONF_INTERNAL_KEY: secret},
            options={**import_data, CONF_CLIENT_KEYS: keys_to_options([internal])},
        )

    async def async_step_library_client(self, user_input: dict | None = None):
        """A client: the primary's URL and this box's client key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            url, error = await _async_validate_source(
                self.hass, user_input[CONF_SOURCE_URL], user_input[CONF_SOURCE_KEY]
            )
            if error is None:
                return self.async_create_entry(
                    title=LIBRARY_TITLE,
                    data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_CLIENT},
                    options={
                        CONF_SOURCE_URL: url,
                        CONF_SOURCE_KEY: user_input[CONF_SOURCE_KEY].strip(),
                        CONF_CACHE_CAP_GB: DEFAULT_CACHE_CAP_GB,
                        CONF_SYNC_INTERVAL: DEFAULT_SYNC_INTERVAL_MIN,
                    },
                )
            errors = {"base": error}
        defaults = {CONF_SOURCE_URL: (user_input or {}).get(CONF_SOURCE_URL, "")}
        return self.async_show_form(
            step_id="library_client",
            data_schema=vol.Schema(_source_fields(defaults)),
            errors=errors,
            description_placeholders=SOURCE_URL_PLACEHOLDERS,
        )

    async def async_step_frame(self, user_input: dict | None = None):
        """Pair a TV. A frame needs the library first."""
        from .enrolled_frames import frame_library_available

        if self._legacy_entries_present():
            return self.async_abort(reason="legacy_entries_present")
        if not frame_library_available(self.hass):
            return self.async_abort(reason="library_required")
        _LOGGER.debug("Flow step_frame: user_input=%s", bool(user_input))
        errors: dict[str, str] | None = None
        if user_input is not None:
            self._host = _normalize_host(user_input[CONF_HOST])
            self._name = user_input.get(CONF_NAME, "Samsung Frame")
            _LOGGER.debug("User provided host=%s name=%s", self._host, self._name)
            port, info = await async_probe_device_info(self._host)
            if not port:
                _LOGGER.debug("Probe failed for host=%s", self._host)
                errors = {"base": RESULT_CANNOT_CONNECT}
            else:
                self._port = port
                self._device_info = info or {}
                dev = self._device_info.get("device", {}) if isinstance(self._device_info, dict) else {}
                self._duid = dev.get("duid") or dev.get("udn") or self._host
                _LOGGER.info(
                    "Probe selected: host=%s port=%s duid/udn=%s",
                    self._host,
                    self._port,
                    self._duid,
                )
                # Set unique id early; update host on duplicates
                await self.async_set_unique_id(self._duid, raise_on_progress=False)
                self._abort_if_unique_id_configured(updates={CONF_HOST: self._host, CONF_PORT: self._port})
                # If device info indicates legacy/encrypted models, offer encrypted pairing path
                model = (self._device_info or {}).get("device", {}).get("modelName")
                if model and isinstance(model, str) and model.upper().startswith(("H", "J")):
                    self._port = ENCRYPTED_WEBSOCKET_PORT
                    self.context["title_placeholders"] = {"device": self._name or self._host}
                    return await self.async_step_encrypted_pairing()
                self.context["title_placeholders"] = {"device": self._name or self._host}
                return await self.async_step_pairing()

        # Scan when the form is shown, once per flow: a re-shown form reuses the list.
        # Ignored TVs are listed: the user opened Add a frame on purpose.
        if self._found_tvs is None:
            self._found_tvs = unconfigured(self.hass, await async_scan_tvs(self.hass), include_ignored=True)
        return self.async_show_form(
            step_id="frame",
            data_schema=_frame_schema(self._found_tvs),
            errors=errors or {},
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Library entries and frame entries have different options."""
        if entry_kind(config_entry) == KIND_LIBRARY:
            return LibraryOptionsFlow(config_entry)
        return OptionsFlowHandler(config_entry)

    async def async_step_pairing(self, user_input: dict | None = None):
        from .enrolled_frames import frame_library_available
        from .primary_writer import enrolled_writes_required

        _LOGGER.debug(
            "Flow step_pairing: host=%s port=%s token_present=%s submitted=%s",
            self._host,
            self._port,
            bool(self._token),
            bool(user_input),
        )
        errors: dict[str, str] = {}
        enrolled = enrolled_writes_required(self.hass)
        if enrolled and not frame_library_available(self.hass):
            return self.async_abort(reason="library_required")
        if user_input is not None:
            assert self._host and self._port
            # Use a persistent token_file path to guarantee we can read the token after acceptance
            safe_host = str(self._host).replace("/", "_").replace(".", "_")
            token_file_path = None
            if not enrolled:
                token_file_path = self.hass.config.path(f"pairing_tokens/token_{safe_host}.txt")
                try:
                    await self.hass.async_add_executor_job(
                        partial(os.makedirs, os.path.dirname(token_file_path), exist_ok=True)
                    )
                except Exception:  # noqa: BLE001
                    pass
            _LOGGER.debug("Pairing token_file_path=%s", token_file_path)
            result = await async_try_connect(self._host, self._port, self._token, token_file_path=token_file_path)
            if result.result == RESULT_SUCCESS:
                self._token = result.token or self._token
                _LOGGER.info("Pairing success: host=%s token_present=%s", self._host, bool(self._token))
                data = {
                    CONF_KIND: KIND_FRAME,
                    CONF_HOST: self._host,
                    CONF_PORT: self._port,
                    CONF_NAME: self._name,
                    CONF_DUID: self._duid,
                }
                # Persist method for parity; encrypted step sets port to ENCRYPTED_WEBSOCKET_PORT
                if self._port == ENCRYPTED_WEBSOCKET_PORT:
                    data["method"] = "encrypted"
                else:
                    data["method"] = "websocket"
                if self._token:
                    data["token"] = self._token
                return await self._async_finish_frame(data)
            if result.result == RESULT_AUTH_MISSING:
                _LOGGER.debug("Pairing pending (auth_missing): host=%s", self._host)
                errors = {"base": RESULT_AUTH_MISSING}
            elif result.result == RESULT_CANNOT_CONNECT:
                _LOGGER.debug("Pairing failed (cannot_connect): host=%s", self._host)
                errors = {"base": RESULT_CANNOT_CONNECT}
            else:
                _LOGGER.debug("Pairing failed (not_supported): host=%s", self._host)
                errors = {"base": RESULT_NOT_SUPPORTED}

        self.context["title_placeholders"] = {"device": self._name or self._host}
        return self.async_show_form(
            step_id="pairing",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"device": self._name or self._host},
        )

    async def async_step_encrypted_pairing(self, user_input: dict | None = None):
        from .enrolled_frames import frame_library_available
        from .primary_writer import enrolled_writes_required

        if enrolled_writes_required(self.hass) and not frame_library_available(self.hass):
            return self.async_abort(reason="library_required")
        _LOGGER.debug("Flow step_encrypted_pairing: host=%s submitted=%s", self._host, bool(user_input))
        errors: dict[str, str] = {}
        if self._encrypted_auth is None and self._host:
            try:
                self._encrypted_auth = await async_encrypted_start_pairing(self._host)
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Encrypted pairing start failed: %r", err, exc_info=True)
                errors = {"base": RESULT_CANNOT_CONNECT}

        if user_input is not None and self._encrypted_auth is not None:
            pin = user_input.get("pin")
            res = await async_encrypted_try_pin(self._encrypted_auth, pin)
            if res.result == RESULT_SUCCESS:
                data = {
                    CONF_KIND: KIND_FRAME,
                    CONF_HOST: self._host,
                    CONF_PORT: self._port,
                    CONF_NAME: self._name,
                    CONF_DUID: self._duid,
                    "token": res.token,
                    "session_id": res.session_id,
                }
                return await self._async_finish_frame(data)
            errors = {"base": RESULT_INVALID_PIN}

        self.context["title_placeholders"] = {"device": self._name or self._host}
        return self.async_show_form(
            step_id="encrypted_pairing",
            data_schema=vol.Schema({vol.Required("pin"): str}),
            errors=errors,
            description_placeholders={"device": self._name or self._host},
        )

    async def _async_finish_frame(self, data: dict[str, Any]):
        """After pairing: offer the 2.x frame databases, if any, then create the entry."""
        from .enrolled_frames import frame_library_available
        from .primary_writer import enrolled_writes_required

        if enrolled_writes_required(self.hass):
            if not frame_library_available(self.hass):
                return self.async_abort(reason="library_required")
            return self.async_create_entry(title=self._name or self._host, data=data)
        self._frame_data = data
        found = await self.hass.async_add_executor_job(
            adoption.scan_frame_dbs, self.hass.config.path(LEGACY_DB_DIR)
        )
        # Taken: a frame entry still to copy it (its path), or one that
        # adopted it (3.1 keeps only the old entry ID once the copy is done).
        entries = frame_entries(self.hass)
        taken = {entry.data.get(CONF_ADOPT_FRAME_DB) for entry in entries}
        taken_ids = {entry.data.get(CONF_ADOPTED_FRAME_ID) for entry in entries} - {None}
        self._frame_candidates = [
            found_db
            for found_db in found
            if found_db.path not in taken and found_db.old_entry_id not in taken_ids
        ]
        if not self._frame_candidates:
            return self.async_create_entry(title=self._name or self._host, data=data)
        return await self.async_step_frame_adopt()

    async def async_step_frame_adopt(self, user_input: dict | None = None):
        """Choose a 2.x frame database to adopt (copied at the entry's first setup)."""
        from .primary_writer import enrolled_writes_required

        if enrolled_writes_required(self.hass):
            return self.async_abort(reason="library_required")
        candidates = self._frame_candidates
        if user_input is not None:
            data = dict(self._frame_data)
            choice = user_input.get(CONF_ADOPT_FRAME_DB)
            if len(candidates) == 1 and choice is True:
                data[CONF_ADOPT_FRAME_DB] = candidates[0].path
            elif choice in {candidate.path for candidate in candidates}:
                data[CONF_ADOPT_FRAME_DB] = choice
            return self.async_create_entry(title=self._name or self._host, data=data)
        if len(candidates) == 1:
            field = {vol.Optional(CONF_ADOPT_FRAME_DB, default=True): BooleanSelector()}
        else:
            options = [SelectOptionDict(value=adoption.DONT_ADOPT, label="Don't adopt")]
            options += [SelectOptionDict(value=c.path, label=c.label) for c in candidates]
            field = {
                vol.Required(CONF_ADOPT_FRAME_DB, default=adoption.DONT_ADOPT): SelectSelector(
                    SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
                )
            }
        return self.async_show_form(
            step_id="frame_adopt",
            data_schema=vol.Schema(field),
            description_placeholders={"candidates": "\n".join(c.label for c in candidates)},
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]):
        """Handle re-authentication when the stored token is no longer valid."""
        if entry_data.get(DATA_REAUTH_CONNECTION) == REAUTH_CONNECTION_IP_CONTROL:
            return await self.async_step_ip_control()

        self._host = entry_data.get(CONF_HOST)
        self._port = entry_data.get(CONF_PORT)
        self._name = entry_data.get(CONF_NAME)
        self._duid = entry_data.get(CONF_DUID)
        _LOGGER.debug("Flow step_reauth: host=%s port=%s", self._host, self._port)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict | None = None):
        """Re-pair with the TV and update the stored token."""
        from .enrolled_frames import frame_library_available
        from .primary_writer import enrolled_writes_required

        enrolled = enrolled_writes_required(self.hass)
        if enrolled and not frame_library_available(self.hass):
            return self.async_abort(reason="library_required")
        errors: dict[str, str] = {}
        if user_input is not None and self._host:
            safe_host = str(self._host).replace("/", "_").replace(".", "_")
            token_file_path = None
            if not enrolled:
                token_file_path = self.hass.config.path(f"pairing_tokens/token_{safe_host}.txt")
                try:
                    await self.hass.async_add_executor_job(
                        partial(os.makedirs, os.path.dirname(token_file_path), exist_ok=True)
                    )
                except Exception:  # noqa: BLE001
                    pass
            # Re-pair without the old token to force a fresh acceptance + token.
            result = await async_try_connect(self._host, self._port or 8002, None, token_file_path=token_file_path)
            if result.result == RESULT_SUCCESS:
                entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
                _LOGGER.info("Reauth success: host=%s", self._host)
                return self.async_update_reload_and_abort(entry, data={**entry.data, "token": result.token or entry.data.get("token")})
            if result.result == RESULT_AUTH_MISSING:
                errors = {"base": RESULT_AUTH_MISSING}
            elif result.result == RESULT_CANNOT_CONNECT:
                errors = {"base": RESULT_CANNOT_CONNECT}
            else:
                errors = {"base": RESULT_NOT_SUPPORTED}

        self.context["title_placeholders"] = {"device": self._name or self._host}
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"device": self._name or self._host},
        )

    async def async_step_dhcp(self, discovery_info):
        """Enrich an already-configured TV with its MAC (for Wake-on-LAN).

        Purely additive: if a DHCP lease matches a configured entry's host and
        no MAC is set yet, store it as the WoL default. Never starts a
        user-facing flow.
        """
        ip = getattr(discovery_info, "ip", None)
        raw_mac = getattr(discovery_info, "macaddress", None)
        if ip and raw_mac:
            mac = format_mac(raw_mac)
            for entry in frame_entries(self.hass):
                if entry.data.get(CONF_HOST) == ip and not entry.options.get("mac_address"):
                    _LOGGER.debug("DHCP: storing MAC %s for %s", mac, ip)
                    self.hass.config_entries.async_update_entry(entry, options={**entry.options, "mac_address": mac})
                    break
        if library_entry(self.hass) is None:
            return self.async_abort(reason="library_required")
        return self.async_abort(reason="already_configured")

    async def async_step_zeroconf(self, discovery_info):
        """Handle a Samsung TV discovered via zeroconf (_samsungmsf._tcp)."""
        props = getattr(discovery_info, "properties", {}) or {}
        raw_host = getattr(discovery_info, "host", "") or ""
        _LOGGER.debug("Zeroconf discovery: host=%s props=%s", raw_host, props)
        return await self._async_handle_discovered_host(raw_host, props.get("fn"))

    async def async_step_ssdp(self, discovery_info):
        """Handle a Samsung TV found by Home Assistant's SSDP discovery (DIAL or MediaRenderer).

        ``discovery_info`` is an ``SsdpServiceInfo``, read by attribute: its
        module moved between Home Assistant versions.
        """
        raw_host = ssdp_info_host(discovery_info) or ""
        upnp = getattr(discovery_info, "upnp", None) or {}
        _LOGGER.debug("SSDP discovery: host=%s st=%s", raw_host, getattr(discovery_info, "ssdp_st", None))
        return await self._async_handle_discovered_host(raw_host, upnp.get("friendlyName"))

    async def async_step_integration_discovery(self, discovery_info: dict[str, Any]):
        """Handle a TV the library-setup scan found (``{"host": ip}``)."""
        raw_host = str((discovery_info or {}).get(CONF_HOST) or "")
        _LOGGER.debug("Integration discovery: host=%s", raw_host)
        return await self._async_handle_discovered_host(raw_host, None)

    async def _async_handle_discovered_host(self, raw_host: str, fallback_name: str | None):
        """Probe a discovered host, claim its unique ID, then ask to confirm.

        Shared by SSDP, zeroconf and the library-setup scan: one unique ID (the
        duid) per TV, so the second source aborts with ``already_in_progress``.
        The probe is quiet: discovery runs unasked and logs at debug only.
        """
        from .enrolled_frames import frame_library_available

        if self._legacy_entries_present():
            return self.async_abort(reason="legacy_entries_present")
        if not frame_library_available(self.hass):
            return self.async_abort(reason="library_required")
        host = _normalize_host(raw_host)
        if not host:
            return self.async_abort(reason="cannot_connect")

        port, info = await async_probe_device_info(host, quiet=True)
        if not frame_library_available(self.hass):
            return self.async_abort(reason="library_required")
        if not port:
            return self.async_abort(reason="cannot_connect")
        self._host = host
        self._port = port
        self._device_info = info or {}
        dev = self._device_info.get("device", {}) if isinstance(self._device_info, dict) else {}
        self._duid = dev.get("duid") or dev.get("udn") or host
        self._name = dev.get("name") or fallback_name or "Samsung Frame"

        await self.async_set_unique_id(self._duid)
        # A metadata probe may fall back to a port that cannot use the pairing.
        self._abort_if_unique_id_configured(updates={CONF_HOST: self._host})

        self.context["title_placeholders"] = {"device": self._name or self._host}
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(self, user_input: dict | None = None):
        """Confirm setup of a discovered TV, then continue to pairing."""
        if user_input is not None:
            model = (self._device_info or {}).get("device", {}).get("modelName")
            if model and isinstance(model, str) and model.upper().startswith(("H", "J")):
                self._port = ENCRYPTED_WEBSOCKET_PORT
                return await self.async_step_encrypted_pairing()
            return await self.async_step_pairing()

        self.context["title_placeholders"] = {"device": self._name or self._host}
        return self.async_show_form(
            step_id="discovery_confirm",
            description_placeholders={"device": self._name or self._host},
        )

    async def async_step_reconfigure(self, user_input: dict | None = None):
        """Choose which per-TV connection should be reconfigured."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is not None and entry_kind(entry) == KIND_LIBRARY:
            return self.async_abort(reason="use_library_options")
        device = entry.data.get(CONF_NAME, entry.title) if entry else "Samsung Frame"
        self.context["title_placeholders"] = {"device": device}
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=["reconfigure_connection", "ip_control"],
            description_placeholders={"device": device},
        )

    async def async_step_reconfigure_connection(self, user_input: dict | None = None):
        """Change the TV's IP/name without removing the integration."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors: dict[str, str] = {}
        if user_input is not None and entry:
            new_host = _normalize_host(user_input[CONF_HOST])
            port, info = await async_probe_device_info(new_host)
            if not port:
                errors = {"base": RESULT_CANNOT_CONNECT}
            else:
                dev = (info or {}).get("device", {}) if isinstance(info, dict) else {}
                duid = dev.get("duid") or dev.get("udn")
                # Guard against pointing the entry at a different TV.
                if duid and entry.unique_id and duid != entry.unique_id:
                    return self.async_abort(reason="wrong_device")
                new_data = {**entry.data, CONF_HOST: new_host, CONF_PORT: port}
                if user_input.get(CONF_NAME):
                    new_data[CONF_NAME] = user_input[CONF_NAME]
                return self.async_update_reload_and_abort(entry, data=new_data)

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=(entry.data.get(CONF_HOST) if entry else "")): str,
                vol.Optional(CONF_NAME, default=(entry.data.get(CONF_NAME, "Samsung Frame") if entry else "Samsung Frame")): str,
            }
        )
        return self.async_show_form(step_id="reconfigure_connection", data_schema=schema, errors=errors)

    async def async_step_ip_control(self, user_input: dict | None = None):
        """Pair Samsung IP Control after an explicit user submission."""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None:
            return self.async_abort(reason=RESULT_CANNOT_CONNECT)

        device = entry.data.get(CONF_NAME, entry.title)
        self.context["title_placeholders"] = {"device": device}
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                token, port = await async_pair_ip_control(self.hass, entry.data[CONF_HOST])
            except IPControlTransportError:
                errors = {"base": "ip_control_cannot_connect"}
            except IPControlAuthError:
                errors = {"base": "ip_control_rejected"}
            except IPControlUnavailableError:
                errors = {"base": "ip_control_unavailable"}
            except IPControlProtocolError:
                errors = {"base": "ip_control_pairing_failed"}
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data={
                        **entry.data,
                        CONF_IP_CONTROL_TOKEN: token,
                        CONF_IP_CONTROL_PORT: port,
                    },
                    reason="ip_control_pairing_successful",
                )

        return self.async_show_form(
            step_id="ip_control",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"device": device},
        )


# Options flow: section key -> the flat option keys it contains. Single source
# of truth used to flatten the nested section payload on save. AI tagging and
# the folders live on the library entry; TV storage cleanup is gone.
OPTION_SECTIONS: dict[str, list[str]] = {
    "image": [CONF_RESIZE_MODE],
    "power": ["mac_address", "use_wol_before_on", "use_power_key_on_off"],
    "advanced": [CONF_ENABLE_ART_SETTINGS, "diagnostics_verbose"],
}

_TEXT = TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))
_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


# Frame options flow
class OptionsFlowHandler(config_entries.OptionsFlow):
    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:  # type: ignore[name-defined]
        self._entry = config_entry

    async def async_step_init(self, user_input: dict | None = None):
        if user_input is not None:
            # Section data is returned nested under each section key; flatten it
            # back to flat option keys. Merge with existing options so settings
            # managed by entities (slideshow, matte, favorites) are preserved.
            flat: dict = {}
            for value in user_input.values():
                if isinstance(value, dict):
                    flat.update(value)
                # (no top-level fields in this form)
            merged = {**(self._entry.options or {}), **flat}
            return self.async_create_entry(title="", data=merged)

        opts = self._entry.options or {}

        image_schema = vol.Schema(
            {
                vol.Optional(CONF_RESIZE_MODE, default=opts.get(CONF_RESIZE_MODE, DEFAULT_RESIZE_MODE)): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=RESIZE_MODE_SMART, label="Smart (fills the screen with the best 16:9 crop)"),
                            SelectOptionDict(value=RESIZE_MODE_CROP, label="Center Crop (fills from the center; may trim edges)"),
                            SelectOptionDict(value=RESIZE_MODE_FIT, label="Fit Black (whole image, black bars)"),
                            SelectOptionDict(value=RESIZE_MODE_BLUR, label="Fit Blurred (whole image, blurred sides)"),
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )

        power_schema = vol.Schema(
            {
                vol.Optional("mac_address", default=opts.get("mac_address", "")): _TEXT,
                vol.Optional("use_wol_before_on", default=opts.get("use_wol_before_on", False)): BooleanSelector(),
                vol.Optional("use_power_key_on_off", default=opts.get("use_power_key_on_off", False)): BooleanSelector(),
            }
        )

        advanced_schema = vol.Schema(
            {
                vol.Optional(
                    CONF_ENABLE_ART_SETTINGS,
                    default=opts.get(CONF_ENABLE_ART_SETTINGS, DEFAULT_ENABLE_ART_SETTINGS),
                ): BooleanSelector(),
                vol.Optional("diagnostics_verbose", default=opts.get("diagnostics_verbose", False)): BooleanSelector(),
            }
        )

        schema = vol.Schema(
            {
                "image": section(image_schema, {"collapsed": False}),
                "power": section(power_schema, {"collapsed": True}),
                "advanced": section(advanced_schema, {"collapsed": True}),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)


# Library options flow
class LibraryOptionsFlow(config_entries.OptionsFlow):
    """Primary: AI, folders and keys. Client: source. Both: cache, sync and notifications."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry
        self._new_secret: str | None = None
        self._new_name: str | None = None

    def _options(self) -> dict:
        return dict(self._entry.options or {})

    def _keys(self) -> list[ClientKey]:
        return keys_from_options(self._entry.options or {})

    def _save(self, updates: dict):
        return self.async_create_entry(title="", data={**self._options(), **updates})

    async def async_step_init(self, user_input: dict | None = None):
        from .enrolled_frames import FRAME_RUNTIME_OPTION
        from .primary_writer import ENROLLMENT_OPTION

        if self._entry.data.get(CONF_ROLE) == ROLE_CLIENT:
            menu = ["source", "cache"]
        else:
            options = self._entry.options
            menu = ["ai", "folders"]
            if ENROLLMENT_OPTION not in options or options.get(FRAME_RUNTIME_OPTION):
                menu.append("cache")
            menu.extend(["client_keys_add", "client_keys_revoke", "recreate_internal_key"])
        menu.append("notifications")
        # Own step id: "init" carries the frame form's translations.
        return self.async_show_menu(step_id="library", menu_options=menu)

    async def async_step_library(self, user_input: dict | None = None):
        return await self.async_step_init(user_input)

    async def async_step_notifications(self, user_input: dict | None = None):
        """Choose the phones that get problem messages, and test them."""
        stored = self._options().get(CONF_NOTIFY_ACTIONS)
        saved = [v for v in (stored if isinstance(stored, list) else [stored]) if isinstance(v, str)]
        chosen, send_test = saved, False
        tv_faults = self._options().get(CONF_NOTIFY_TV_FAULTS) is True
        photos = self._options().get(CONF_NOTIFY_PHOTOS) is True
        saved_tags = clean_selection(self._options().get(CONF_NOTIFY_PHOTO_TAGS))
        chosen_tags = saved_tags
        quiet_on, start, end = quiet_hours(self._entry)
        start_shown, end_shown = start.isoformat(), end.isoformat()
        errors: dict[str, str] = {}
        placeholders: dict[str, str] | None = None
        if user_input is not None:
            chosen = user_input.get(CONF_NOTIFY_ACTIONS, [])
            send_test = user_input.get("send_test", False)
            photos = user_input.get(CONF_NOTIFY_PHOTOS, False) is True
            chosen_tags = clean_selection(user_input.get(CONF_NOTIFY_PHOTO_TAGS, []))
            tv_faults = user_input.get(CONF_NOTIFY_TV_FAULTS, False)
            quiet_on = user_input.get(CONF_NOTIFY_QUIET_HOURS, quiet_on) is True
            start_shown = dt_util.parse_time(user_input.get(CONF_NOTIFY_QUIET_START, start_shown)).isoformat()
            end_shown = dt_util.parse_time(user_input.get(CONF_NOTIFY_QUIET_END, end_shown)).isoformat()
            updates = {
                CONF_NOTIFY_ACTIONS: chosen,
                CONF_NOTIFY_TV_FAULTS: tv_faults,
                CONF_NOTIFY_PHOTOS: photos,
                CONF_NOTIFY_PHOTO_TAGS: chosen_tags,
                CONF_NOTIFY_QUIET_HOURS: quiet_on,
                CONF_NOTIFY_QUIET_START: start_shown,
                CONF_NOTIFY_QUIET_END: end_shown,
            }
            if not send_test:
                return self._save(updates)
            if not chosen:
                errors = {"base": "test_needs_phone"}
            else:
                sender = self.hass.data.get(DOMAIN, {}).get(ALERT_SENDER_KEY)
                failed = await sender.async_send_test(chosen) if sender else chosen
                if not failed:
                    return self._save(updates)
                errors = {"base": "test_failed"}
                placeholders = {"failed": ", ".join(failed)}

        actions = sorted(
            f"notify.{name}"
            for name in self.hass.services.async_services_for_domain("notify")
            if name not in ("send_message", "persistent_notification")
        )
        # A saved or ticked action that is gone stays in the list, to be unticked.
        actions = list(dict.fromkeys([*actions, *saved, *chosen]))
        library_tags = await async_library_tags(self.hass) or []
        tag_options = sorted({*library_tags, *saved_tags, *chosen_tags})
        schema = vol.Schema(
            {
                vol.Optional(CONF_NOTIFY_ACTIONS, default=chosen): SelectSelector(
                    SelectSelectorConfig(options=actions, multiple=True, mode=SelectSelectorMode.LIST)
                ),
                vol.Optional(CONF_NOTIFY_TV_FAULTS, default=tv_faults): BooleanSelector(),
                vol.Optional(CONF_NOTIFY_PHOTOS, default=photos): BooleanSelector(),
                vol.Optional(CONF_NOTIFY_PHOTO_TAGS, default=chosen_tags): SelectSelector(
                    SelectSelectorConfig(options=tag_options, multiple=True, mode=SelectSelectorMode.DROPDOWN)
                ),
                vol.Optional(CONF_NOTIFY_QUIET_HOURS, default=quiet_on): BooleanSelector(),
                vol.Optional(CONF_NOTIFY_QUIET_START, default=start_shown): TimeSelector(),
                vol.Optional(CONF_NOTIFY_QUIET_END, default=end_shown): TimeSelector(),
                vol.Optional("send_test", default=send_test): BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="notifications",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    # -- primary --------------------------------------------------------------

    async def async_step_ai(self, user_input: dict | None = None):
        if user_input is not None:
            return self._save(user_input)
        return self.async_show_form(step_id="ai", data_schema=vol.Schema(_ai_fields(self._options())))

    async def async_step_folders(self, user_input: dict | None = None):
        options = self._options()
        errors = {}
        if user_input is not None:
            options.update(user_input)
            errors = await _async_folder_errors(self.hass, options)
            if not errors:
                if options.get(CONF_INBOX_COORDINATION_DIR) == "":
                    options.pop(CONF_INBOX_COORDINATION_DIR)
                return self.async_create_entry(title="", data=options)
        fields = _folder_fields(options)
        fields[vol.Optional(CONF_INBOX_COORDINATION_DIR, default=options.get(CONF_INBOX_COORDINATION_DIR, ""))] = _TEXT
        return self.async_show_form(step_id="folders", data_schema=vol.Schema(fields), errors=errors)

    async def async_step_client_keys_add(self, user_input: dict | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            name = (user_input.get("name") or "").strip()
            keys = self._keys()
            if not name:
                errors = {"name": "name_required"}
            elif any(key.name == name for key in keys):
                errors = {"name": "name_in_use"}
            else:
                secret, key = new_key(name)
                # Stored now, so the key works even if the dialog is closed
                # before the confirmation; only the digest is stored.
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    options={**self._options(), CONF_CLIENT_KEYS: keys_to_options([*keys, key])},
                )
                self._new_secret = secret
                self._new_name = name
                return await self.async_step_client_keys_created()
        return self.async_show_form(
            step_id="client_keys_add",
            data_schema=vol.Schema({vol.Required("name"): _TEXT}),
            errors=errors,
        )

    async def async_step_client_keys_created(self, user_input: dict | None = None):
        """Show the new secret once. Closing this step forgets it."""
        if user_input is not None or self._new_secret is None:
            self._new_secret = None
            return self._save({})
        return self.async_show_form(
            step_id="client_keys_created",
            data_schema=vol.Schema({}),
            description_placeholders={"name": self._new_name or "", "secret": self._new_secret},
        )

    async def async_step_client_keys_revoke(self, user_input: dict | None = None):
        keys = self._keys()
        revocable = [key for key in keys if not key.internal]
        if not revocable:
            return self.async_abort(reason="no_client_keys")
        if user_input is not None:
            revoke = set(user_input.get("keys") or [])
            kept = [key for key in keys if key.internal or key.key_id not in revoke]
            return self._save({CONF_CLIENT_KEYS: keys_to_options(kept)})

        runtime = getattr(self._entry, "runtime_data", None)
        last_seen = getattr(runtime, "last_seen", None)

        def _label(key: ClientKey) -> str:
            seen = last_seen.get(key.key_id) if last_seen is not None else None
            return f"{key.name} (last seen {seen[:16].replace('T', ' ')})" if seen else f"{key.name} (never used)"

        return self.async_show_form(
            step_id="client_keys_revoke",
            data_schema=vol.Schema(
                {
                    vol.Optional("keys", default=[]): SelectSelector(
                        SelectSelectorConfig(
                            options=[SelectOptionDict(value=key.key_id, label=_label(key)) for key in revocable],
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
        )

    async def async_step_recreate_internal_key(self, user_input: dict | None = None):
        """Replace the loopback key; the library reloads with the new one."""
        if user_input is not None:
            secret, internal = new_key(INTERNAL_KEY_NAME, internal=True)
            others = [key for key in self._keys() if not key.internal]
            options = {**self._options(), CONF_CLIENT_KEYS: keys_to_options([internal, *others])}
            self.hass.config_entries.async_update_entry(
                self._entry,
                data={**self._entry.data, CONF_INTERNAL_KEY: secret},
                options=options,
            )
            return self.async_create_entry(title="", data=options)
        return self.async_show_form(step_id="recreate_internal_key", data_schema=vol.Schema({}))

    # -- client ---------------------------------------------------------------

    async def async_step_source(self, user_input: dict | None = None):
        errors: dict[str, str] = {}
        if user_input is not None:
            url, error = await _async_validate_source(
                self.hass, user_input[CONF_SOURCE_URL], user_input[CONF_SOURCE_KEY],
                saved_url=self._options().get(CONF_SOURCE_URL) or "",
            )
            if error is None:
                return self._save(
                    {CONF_SOURCE_URL: url, CONF_SOURCE_KEY: user_input[CONF_SOURCE_KEY].strip()}
                )
            errors = {"base": error}
        return self.async_show_form(
            step_id="source",
            data_schema=vol.Schema(_source_fields(self._options())),
            errors=errors,
            description_placeholders=SOURCE_URL_PLACEHOLDERS,
        )

    async def async_step_cache(self, user_input: dict | None = None):
        if user_input is not None:
            return self._save(
                {
                    CONF_CACHE_CAP_GB: int(user_input[CONF_CACHE_CAP_GB]),
                    CONF_SYNC_INTERVAL: int(user_input[CONF_SYNC_INTERVAL]),
                }
            )
        opts = self._options()
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_CACHE_CAP_GB, default=opts.get(CONF_CACHE_CAP_GB, DEFAULT_CACHE_CAP_GB)
                ): NumberSelector(
                    NumberSelectorConfig(min=1, max=100, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="GB")
                ),
                vol.Required(
                    CONF_SYNC_INTERVAL, default=opts.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL_MIN)
                ): NumberSelector(
                    NumberSelectorConfig(min=1, max=1440, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="min")
                ),
            }
        )
        return self.async_show_form(step_id="cache", data_schema=schema)
