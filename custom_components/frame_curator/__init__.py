"""Frame Curator integration."""

import asyncio
import logging
import sqlite3
from contextlib import closing
from functools import partial

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

# Qualified: importing the ``library_runtime`` submodule rebinds that name
# on this package, so the roles helper must not be imported bare.
from . import migration, roles
from .alert_sender import async_setup_alert_sender, has_told
from .api import ArtworkDecodeError, DeviceUnavailableError, TvAsleepError
from .cache import CACHE_DIR
from .const import (
    CONF_LIBRARY_DIR,
    CONF_RESIZE_MODE,
    CONF_ROLE,
    DEFAULT_LIBRARY_DIR,
    DEFAULT_RESIZE_MODE,
    DOMAIN,
    KIND_LIBRARY,
    ROLE_CLIENT,
    ROLE_PRIMARY,
    resolve_matte,
)
from .database import async_adopt_frame_database, async_prepare_entry_database
from .entity_migration import async_migrate_entity_ids, clear_adoption_paths
from .file_access import (
    LocalFileTooLargeError,
    UnsafeLocalPathError,
    bare_name_root,
    ensure_allowed_local_path,
    is_bare_upload_name,
    is_local_media_identifier,
    open_regular_local_file,
    read_limited_bytes,
    resolve_upload_source,
)
from .frame_runtime import FrameRuntime, windows_from_options
from .frame_store import StaleGeneration
from .image_access import UnsafeImageError
from .ip_control_actions import (
    IP_CONTROL_ACTIONS,
    async_execute_ip_control_action,
)
from .log_safety import artwork_source_for_log, install_credential_log_filters
from .playlist import current as playlist_current
from .runtime import SamsungFrameConfigEntry, SamsungFrameRuntimeData
from .targets import async_resolve_action_targets
from .tv_repairs import async_remove_tv_repairs, async_start_tv_repairs

# This integration is configured via the UI only (config entries), not YAML.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# The bulk_delete_blocked repair, worded for a refused Purge Database.
ISSUE_PURGE_BLOCKED = "bulk_delete_blocked_purge"
# 2.1.5: library_restore was called with the deprecated field `target`.
ISSUE_RESTORE_TARGET = "library_restore_target_deprecated"


async def async_setup(hass: HomeAssistant, config) -> bool:
    """Set up domain-wide interfaces shared by every Frame entry."""
    from .frontend import async_register_frontend
    from .index import async_setup_index
    from .share_api import register_share_views

    register_share_views(hass)
    # The card index commands and the local thumbnail and image views.
    async_setup_index(hass)
    _register_domain_actions(hass)
    # Problem messages to phones; it loads its state and sends nothing here.
    await async_setup_alert_sender(hass)
    # The dashboard card ships with the integration.
    await async_register_frontend(hass)
    return True


PLATFORMS = ["media_player", "number", "switch", "select", "text", "image", "sensor", "button"]

# Frame entities the playlist superseded: (platform, unique ID suffix).
SUPERSEDED_ENTITIES = (
    ("text", "slideshow_filter"),
    ("select", "slideshow_source"),
    ("switch", "favorites_filter"),
)


def _remove_superseded_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop registry entries of superseded frame entities. Idempotent."""
    registry = er.async_get(hass)
    for platform, suffix in SUPERSEDED_ENTITIES:
        entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{suffix}")
        if entity_id is not None:
            _LOGGER.info("Removing superseded entity %s", entity_id)
            registry.async_remove(entity_id)

_LOGGER = logging.getLogger(__name__)

# Protect config-flow pairing too, before an entry or verbose logging exists.
install_credential_log_filters()

MAX_UPLOAD_SOURCE_BYTES = 20 * 1024 * 1024
MAX_REMOTE_REDIRECTS = 5
MIN_KEY_HOLD_SECONDS = 0.1
MAX_KEY_HOLD_SECONDS = 30.0


def _send_magic_packet(mac: str, broadcast_ips: list[str] | None = None) -> None:
    """Send a Wake-on-LAN magic packet to ``mac`` via UDP broadcast.

    Self-contained so it doesn't require the ``wake_on_lan`` integration to be
    set up. Raises on malformed MAC or socket failure so the caller can log it.

    Broadcasts to both the global broadcast address and any provided
    subnet-directed broadcast (e.g. 192.168.68.255), since some switch/AP
    setups only forward the directed broadcast to a sleeping device.
    """
    import socket

    hexmac = mac.replace(":", "").replace("-", "").replace(".", "").strip()
    if len(hexmac) != 12:
        raise ValueError(f"Invalid MAC address: {mac!r}")
    payload = bytes.fromhex("FF" * 6 + hexmac * 16)
    targets = ["255.255.255.255"]
    for ip in broadcast_ips or []:
        if ip and ip not in targets:
            targets.append(ip)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sent = False
        last_error: OSError | None = None
        # Standard WoL ports (9 and 7) on every target broadcast address.
        for ip in targets:
            for port in (9, 7):
                try:
                    sock.sendto(payload, (ip, port))
                    sent = True
                except OSError as err:
                    last_error = err
        if not sent and last_error is not None:
            raise last_error


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old config entries to version 4 (see ``migration.py``)."""
    from .primary_writer import enrolled_writes_required

    if roles.entry_kind(entry) != KIND_LIBRARY and entry.version < 4 and enrolled_writes_required(hass):
        _LOGGER.error("Frame migration requires offline maintenance before writer enrollment")
        return False
    return await migration.async_migrate_entry(hass, entry)


# The frame option ``diagnostics_verbose`` raises these loggers while any
# frame entry has it on; the levels they had before come back when none does.
# Only parents are set: child loggers stay NOTSET and follow them, so Home
# Assistant's own log level for the integration keeps working.
_VERBOSE_LEVELS = {
    "custom_components.frame_curator": logging.DEBUG,
    "frame_curator": logging.DEBUG,
    "samsungtvws": logging.INFO,
}
_VERBOSE_ENTRIES: set[str] = set()
_SAVED_LEVELS: dict[str, int] = {}


def _install_log_safety() -> None:
    """Always on: credential filters, and the token-printing SDK logger clamped."""
    install_credential_log_filters()
    # samsungtvws 3.0.5 includes token values in connection INFO logs.
    logging.getLogger("samsungtvws.connection").setLevel(logging.WARNING)


def _set_verbose_logging(entry_id: str, enabled: bool) -> None:
    """Record one frame's ``diagnostics_verbose`` and apply the union of all frames."""
    if enabled:
        _VERBOSE_ENTRIES.add(entry_id)
    else:
        _VERBOSE_ENTRIES.discard(entry_id)
    if _VERBOSE_ENTRIES:
        if not _SAVED_LEVELS:
            for name, level in _VERBOSE_LEVELS.items():
                logger = logging.getLogger(name)
                _SAVED_LEVELS[name] = logger.level
                logger.setLevel(level)
            _LOGGER.info("Verbose logging enabled for Frame Curator (debug) and samsungtvws (info)")
    elif _SAVED_LEVELS:
        # Restores the levels saved when verbose turned on. A level that
        # Home Assistant's logger integration set while verbose was on (for
        # example logger.set_level) is overwritten here.
        for name, level in _SAVED_LEVELS.items():
            logging.getLogger(name).setLevel(level)
        _SAVED_LEVELS.clear()


def _validate_remote_image_url(hass: HomeAssistant, url: str) -> None:
    """Reject unsafe remote artwork URLs before they reach the HTTP client."""
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
    except ValueError as err:
        raise ServiceValidationError("Remote image URL is invalid") from err

    if scheme not in ("http", "https"):
        raise ServiceValidationError("Unsupported image URL scheme; use HTTP or HTTPS")
    if not hostname:
        raise ServiceValidationError("Remote image URL must include a host")
    if parsed.username is not None or parsed.password is not None:
        raise ServiceValidationError("Remote image URL must not include credentials")
    if not hass.config.is_allowed_external_url(url):
        raise ServiceValidationError("Remote image URL is not trusted; add it to Home Assistant's allowlist_external_urls")


async def _async_read_image_bytes(hass: HomeAssistant, path: str) -> bytes:
    """Return the image bytes to upload, from an http(s) URL or a local path.

    A render host can live elsewhere on the LAN (e.g. a Mac drawing a dashboard),
    so a trusted ``http(s)://`` URL is fetched via HA's shared aiohttp client
    with a 30-second timeout and 20 MiB limit. It never has to be written to this
    host's filesystem first. Local paths keep the existing ``/media``/``/config``
    sandboxing and are read off-loop with the same 20 MiB limit.
    """
    from urllib.parse import urljoin, urlsplit

    parsed_scheme = urlsplit(path).scheme.lower()
    if parsed_scheme in ("http", "https"):
        from aiohttp import ClientError, ClientTimeout
        from homeassistant.helpers.aiohttp_client import async_get_clientsession

        _validate_remote_image_url(hass, path)
        session = async_get_clientsession(hass)
        timeout = ClientTimeout(total=30)
        current_url = path
        redirect_statuses = {301, 302, 303, 307, 308}

        try:
            async with asyncio.timeout(30):
                for redirect_count in range(MAX_REMOTE_REDIRECTS + 1):
                    async with session.get(
                        current_url,
                        timeout=timeout,
                        allow_redirects=False,
                        raise_for_status=False,
                    ) as resp:
                        if resp.status in redirect_statuses:
                            location = resp.headers.get("Location")
                            if not location:
                                raise ServiceValidationError("Remote image redirect is missing a destination")
                            if redirect_count >= MAX_REMOTE_REDIRECTS:
                                raise ServiceValidationError("Remote image exceeded the redirect limit")
                            current_url = urljoin(current_url, location)
                            _validate_remote_image_url(hass, current_url)
                            continue

                        if resp.status != 200:
                            raise ServiceValidationError(f"Remote image returned HTTP {resp.status}")
                        _remote_filename(current_url)
                        if resp.content_length is not None and resp.content_length > MAX_UPLOAD_SOURCE_BYTES:
                            raise ServiceValidationError("Remote image exceeds the 20 MiB limit")
                        image_bytes = bytearray()
                        async for chunk in resp.content.iter_chunked(64 * 1024):
                            if len(image_bytes) + len(chunk) > MAX_UPLOAD_SOURCE_BYTES:
                                raise ServiceValidationError("Remote image exceeds the 20 MiB limit")
                            image_bytes.extend(chunk)
                        return bytes(image_bytes)
        except TimeoutError:
            raise ServiceValidationError("Remote image download timed out after 30 seconds") from None
        except ClientError as err:
            raise ServiceValidationError(f"Remote image download failed ({type(err).__name__})") from None

    if parsed_scheme and "://" in path:
        raise ServiceValidationError("Unsupported image URL scheme; use HTTP or HTTPS")

    def _read() -> bytes:
        try:
            resolved = resolve_upload_source(hass, path)
        except UnsafeLocalPathError as err:
            raise ServiceValidationError(str(err)) from err
        if not resolved.is_file():
            if is_bare_upload_name(path) and bare_name_root(hass)[1]:
                # 2.1.5: a client has no library folder; bare names come from
                # its frame cache, which holds only the art its frames need.
                raise ServiceValidationError(
                    f"{path} is not in this client's frame cache; pass a full path "
                    "or a URL, or upload it on the library primary"
                )
            raise ServiceValidationError("Local artwork file does not exist")
        try:
            with open_regular_local_file(resolved) as handle:
                return read_limited_bytes(handle, MAX_UPLOAD_SOURCE_BYTES)
        except LocalFileTooLargeError:
            raise ServiceValidationError("Local image exceeds the 20 MiB limit") from None
        except (OSError, UnsafeLocalPathError):
            raise ServiceValidationError("Local artwork file could not be read") from None

    return await hass.async_add_executor_job(_read)


def _remote_filename(path: str) -> str:
    """Derive the basename to track on the TV from a local path or URL.

    ``urlsplit().path`` drops any ``?cache-bust`` query from URLs; for a plain
    local path ``urlsplit(path).path == path``, so this is a no-op there.
    """
    from os.path import basename
    from urllib.parse import urlsplit

    filename = basename(urlsplit(path).path)
    if not filename:
        raise ServiceValidationError("Image source must include a filename")
    return filename


async def async_send_wake_on_lan(hass: HomeAssistant, opts, client) -> bool:
    """Send the frame's Wake-on-LAN packet when the options configure it.

    Returns True when a packet went out (then waits 3 s for the TV's network
    to come up), False when WoL is not configured or the send failed.
    """
    if not (opts and opts.get("use_wol_before_on")):
        return False
    mac = opts.get("mac_address")
    if not mac:
        return False
    try:
        # Also try the common /24 broadcast candidate derived
        # from the TV's IP (e.g. .61 -> .255). The global
        # broadcast remains the portable fallback because
        # the TV does not expose its subnet mask here.
        bcasts = []
        host_ip = getattr(client, "host", None)
        if host_ip and host_ip.count(".") == 3:
            bcasts.append(host_ip.rsplit(".", 1)[0] + ".255")
        await hass.async_add_executor_job(_send_magic_packet, mac, bcasts)
        _LOGGER.debug("Sent WoL to %s (broadcasts=%s), sleeping before Art ON", mac, bcasts)
        await asyncio.sleep(3)
    except Exception as wol_err:  # noqa: BLE001
        _LOGGER.warning("WoL send to %s failed: %r", mac, wol_err)
        return False
    return True


async def async_apply_artmode(
    hass: HomeAssistant,
    opts,
    client,
    enabled: bool,
    *,
    verify: bool = False,
    send_wol: bool = True,
    power_key: bool = True,
) -> None:
    """Turn Art Mode on or off, with the frame's Wake-on-LAN and power-key
    options.

    ``verify`` (2.1.1; the set_artmode action and the Art Mode switch) raises
    a HomeAssistantError when the TV did not answer (the asleep message) or
    did not reach the requested state. Without it a TV that did not switch is
    only logged, as before. ``send_wol=False`` skips a Wake-on-LAN packet the
    caller already sent; ``power_key=False`` skips the POWER key step (a retry
    must not toggle the TV again).
    """
    _LOGGER.debug("set_artmode: invoking client on host=%s", getattr(client, "host", "?"))
    checked = {"verify": True} if verify else {}
    power_key = power_key and bool(opts and opts.get("use_power_key_on_off"))
    if enabled and send_wol:
        await async_send_wake_on_lan(hass, opts, client)
    if enabled and power_key:
        # A fully powered-off Frame accepts set_artmode over the art
        # channel but won't physically light the panel. If it still
        # reports off, send the POWER key to wake it, then re-assert
        # Art Mode so it lands on art rather than live TV. The first call
        # is never verified: "still off" is what the POWER key fixes.
        await client.async_set_artmode(True)
        status = await client.async_get_artmode_status()
        if status in ("off", "false", "0", "none"):
            _LOGGER.debug("ON wake: TV still off; sending POWER key to wake")
            try:
                await client.async_send_key("KEY_POWER")
                await asyncio.sleep(3)
                # Verified: the switch and the action report a TV still off.
                await client.async_set_artmode(True, **checked)
            except Exception:  # noqa: BLE001
                if verify:
                    raise
                _LOGGER.debug("ON wake: POWER key path unavailable")
        elif verify and status not in ("on", "true", "1"):
            # No status at all: the TV did not answer.
            raise TvAsleepError
        return
    # Art Mode off with the power key: the POWER key below is the fallback
    # for a TV still on, and a TV that powers off stops answering, so this
    # path is not verified (a TV that is off is the goal).
    await client.async_set_artmode(enabled, **({} if power_key else checked))
    if not enabled and opts and opts.get("use_power_key_on_off"):
        # Re-check quickly; if still on, attempt POWER key once
        status = await client.async_get_artmode_status()
        if status in ("on", "true", "1"):
            _LOGGER.debug("OFF fallback: sending POWER key via websocket remote")
            try:
                # Use the client's identified connection (name + token)
                # so this does not trigger a TV authorization popup.
                await client.async_send_key("KEY_POWER")
                await asyncio.sleep(1.5)
            except Exception:  # noqa: BLE001
                _LOGGER.debug("OFF fallback: POWER key path unavailable")


def _no_kick() -> None:
    """Stand-in for a runtime without a connect loop to kick."""


def art_mode_error(err: BaseException, enabled: bool) -> HomeAssistantError:
    """The HomeAssistantError to report for a failed Art Mode call (2.1.1)."""
    if isinstance(err, HomeAssistantError):
        return err
    if isinstance(err, (DeviceUnavailableError, TimeoutError, ConnectionError, OSError)):
        return TvAsleepError()
    return HomeAssistantError(f"Could not turn Art Mode {'on' if enabled else 'off'}: {err}")


def _names_a_target(call: ServiceCall) -> bool:
    """Whether the call carries a target key, with a usable value or not."""
    return any(str(key) in call.data for key in cv.ENTITY_SERVICE_FIELDS)


def _loaded_primary(hass: HomeAssistant, library: ConfigEntry | None):
    """The primary library's state while its entry is loaded, else None."""
    if library is None or library.data.get(CONF_ROLE) != ROLE_PRIMARY or library.state is not ConfigEntryState.LOADED:
        return None
    runtime = roles.library_runtime(hass)
    if runtime is None or runtime.retiring:
        return None
    return runtime.primary


def _library_database_client(hass: HomeAssistant, db_path: str):
    """A client for the library's own actions: it has no host, no frame database
    and no TV's writer, so it can only use the library database."""
    from .api import SamsungFrameClient

    client = SamsungFrameClient(hass, "")
    client.set_local_db_path(db_path)
    return client


def _register_domain_actions(hass: HomeAssistant) -> None:
    """Register action handlers shared by every loaded Frame."""

    async def _svc_set_artmode(call: ServiceCall) -> None:
        enabled = bool(call.data.get("enabled"))
        _LOGGER.debug("Action set_artmode called: enabled=%s, data=%s", enabled, dict(call.data))
        from .art_mode_on import OFF_MESSAGE, async_cancel_art_mode_on, async_turn_art_mode_on

        targets = await async_resolve_action_targets(hass, call)
        failures: list[tuple[str, HomeAssistantError]] = []
        for target in targets:
            client = target.runtime.client
            host = str(getattr(client, "host", "?"))
            # 2.1.0: a wake attempt on a TV that slept through startup retries
            # the handshake now (a no-op once it has answered).
            kick = getattr(target.runtime, "kick_tv_connect", None)
            if not callable(kick):
                kick = _no_kick
            try:
                if enabled:
                    # 2.1.1: wake when needed, then verified with retries
                    # (the wake kicks the connect loop itself).
                    await async_turn_art_mode_on(
                        hass, target.entry.options, client, kick, runtime=target.runtime
                    )
                else:
                    # 2.1.5 review: an On still running would turn Art Mode
                    # back on after this Off; cancel it first.
                    await async_cancel_art_mode_on(target.runtime, OFF_MESSAGE)
                    try:
                        await async_apply_artmode(
                            hass, target.entry.options, client, False, verify=True
                        )
                    finally:
                        kick()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("set_artmode error on host=%s: %r", host, err)
                failures.append((host, art_mode_error(err, enabled)))
        # 2.1.1: report a TV that did not answer or did not switch, after
        # every target had its try.
        if len(failures) == 1 and len(targets) == 1:
            raise failures[0][1]
        if failures:
            raise HomeAssistantError(
                "; ".join(f"{host}: {error}" for host, error in failures)
            )

    async def _svc_upload_art(call: ServiceCall) -> dict | None:
        path = call.data.get("path")
        tags = call.data.get("tags")
        requested_matte = call.data.get("matte")
        if not path:
            return
        _LOGGER.debug("Action upload_art called: source=%r", artwork_source_for_log(path))
        targets = await async_resolve_action_targets(hass, call)

        if is_local_media_identifier(path):
            artwork = None
            for target in targets:
                if artwork := await target.runtime.client.async_read_local_art(path):
                    break
            if not artwork:
                raise ServiceValidationError("Artwork is not in the tracked local library")
            image_bytes = artwork["data"]
            source_file = artwork["path"]
        else:
            # Preserve the established validation that a source has a usable name.
            _remote_filename(path)
            # HTTP(S) is streamed with limits; a local path is sandboxed and
            # read off-loop. Existing path/URL calls remain compatible.
            image_bytes = await _async_read_image_bytes(hass, path)
            source_file = path

        successes: list[tuple[str, str]] = []
        failures: list[str] = []
        for target in targets:
            client = target.runtime.client
            host = getattr(client, "host", "?")
            matte = requested_matte or resolve_matte(target.entry.options)
            _LOGGER.debug("upload_art: invoking client on host=%s", host)
            try:
                content_id = await client.async_upload_image(
                    image_bytes,
                    matte=matte,
                    source_file=source_file,
                    tags=tags,
                    on_displayed=partial(client.health.rotation, True),
                    require_awake=True,  # this action can be sent to a sleeping TV
                )
                if content_id:
                    successes.append((host, str(content_id)))
                else:
                    failures.append(f"{host}: the TV returned no content ID")
                # A one-off upload: the frame's next fill trims it.
            except Exception as err:  # noqa: BLE001
                # Lower-level errors can include the signed artwork source.
                if isinstance(err, (ArtworkDecodeError, UnsafeImageError)):
                    detail = log_detail = str(err)
                else:
                    log_detail = type(err).__name__
                    detail = str(err) if isinstance(err, HomeAssistantError) else log_detail
                _LOGGER.warning("upload_art failed on host=%s: %s", host, log_detail)
                failures.append(f"{host}: {detail}")
        if failures:
            message = "Upload failed on " + "; ".join(failures)
            if successes:
                message += ". Upload succeeded on " + "; ".join(
                    f"{host}: {content_id}" for host, content_id in successes
                )
            raise HomeAssistantError(message)
        if call.return_response:
            content_ids = [content_id for _, content_id in successes]
            return {
                "content_id": content_ids[0] if len(content_ids) == 1 else None,
                "content_ids": content_ids,
            }
        return None

    # Schema for services
    hass.services.async_register(
        DOMAIN,
        "set_artmode",
        _svc_set_artmode,
        schema=vol.Schema({vol.Required("enabled"): bool, vol.Optional(ATTR_ENTITY_ID): vol.Any(str, list)}),
    )

    async def _svc_send_key(call: ServiceCall) -> None:
        targets = await async_resolve_action_targets(hass, call)
        key = call.data["key"]
        hold_seconds = call.data.get("hold_seconds")
        for target in targets:
            await target.runtime.client.async_send_key(key, hold_seconds=hold_seconds)

    hass.services.async_register(
        DOMAIN,
        "send_key",
        _svc_send_key,
        schema=vol.Schema(
            {
                vol.Required("key"): vol.All(str, vol.Match(r"^KEY_[A-Z0-9_]+$")),
                vol.Optional("hold_seconds"): vol.All(
                    vol.Coerce(float),
                    vol.Range(
                        min=MIN_KEY_HOLD_SECONDS,
                        max=MAX_KEY_HOLD_SECONDS,
                    ),
                ),
                vol.Optional(ATTR_ENTITY_ID): vol.Any(str, list),
            }
        ),
    )

    async def _svc_ip_control(call: ServiceCall) -> None:
        targets = await async_resolve_action_targets(hass, call)
        for target in targets:
            await async_execute_ip_control_action(
                hass,
                target,
                call.service,
            )

    for action in IP_CONTROL_ACTIONS:
        hass.services.async_register(
            DOMAIN,
            action,
            _svc_ip_control,
            schema=vol.Schema({vol.Optional(ATTR_ENTITY_ID): vol.Any(str, list)}),
        )

    hass.services.async_register(
        DOMAIN,
        "upload_art",
        _svc_upload_art,
        schema=vol.Schema(
            {
                vol.Required("path"): str,
                vol.Optional("matte"): str,
                vol.Optional("tags"): str,
                vol.Optional(ATTR_ENTITY_ID): vol.Any(str, list),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _svc_art_diagnostics(call: ServiceCall) -> None:
        targets = await async_resolve_action_targets(hass, call)
        for target in targets:
            await target.runtime.client.async_art_diagnostics()

    hass.services.async_register(
        DOMAIN,
        "art_diagnostics",
        _svc_art_diagnostics,
        schema=vol.Schema({vol.Optional(ATTR_ENTITY_ID): vol.Any(str, list)}),
    )

    # Register Services
    async def async_service_handler(call: ServiceCall) -> dict | None:
        """Handle service calls."""
        from .primary_writer import enrolled_writes_required, refuse_uncovered_write

        primary_action = call.service in ("process_inbox", "sync_library", "tag_untagged")
        if call.service == "purge_database" and enrolled_writes_required(hass):
            await _async_guard_purge(call)
        elif not primary_action:
            refuse_uncovered_write(hass, call.service.replace("_", " "))
        # These act on the authoritative table and the mount: primary only.
        library = roles.library_entry(hass)
        if library is not None and library.data.get(CONF_ROLE) == ROLE_CLIENT:
            raise ServiceValidationError("Only available on the library primary")
        if primary_action and enrolled_writes_required(hass):
            # These actions belong to the enrolled Primary, independently of a TV.
            owners = [(library, None)]
        elif primary_action and not _names_a_target(call) and (primary := _loaded_primary(hass, library)):
            # Without a target these actions never use a TV: a TV's client writes
            # through that TV's writer and database, and both stop when it unloads.
            owners = [(library, _library_database_client(hass, primary.db_path))]
        else:
            owners = [
                (target.entry, target.runtime.client)
                for target in await async_resolve_action_targets(hass, call)
            ]
            if primary_action and library is not None:
                # Every selected frame uses the same authoritative library.
                owners = owners[:1]
        if call.service == "purge_database" and library is not None:
            # The empty table replicates to every box: confirm, and keep a
            # fresh export to restore from before deleting anything.
            await _async_guard_purge(call)
        last_error = None
        for entry, client in owners:
            result = {}
            if call.service == "process_inbox":
                from .curator import ContentCurator

                curator = ContentCurator(hass, entry, client)
                result = await curator.async_process_inbox()
                merged = result.get("merged_duplicates", 0)
                merged_message = f" Merged {merged} byte-identical Inbox images." if merged else ""
                failed_images = _ai_skips(result)
                warning = f" {result['warning']}" if result.get("warning") else ""

                if result.get("error"):
                    persistent_notification.async_create(
                        hass,
                        f"Inbox processing: {result['error']} "
                        f"({result['count']} processed, {result.get('skipped', 0)} skipped).{merged_message}{failed_images}",
                        title="Frame Curator",
                    )
                else:
                    persistent_notification.async_create(
                        hass,
                        f"Processed {result['count']} images from Inbox; {result.get('skipped', 0)} skipped."
                        f"{merged_message}{failed_images}{warning}",
                        title="Frame Curator",
                    )
            elif call.service == "tag_untagged":
                result = await _async_tag_untagged(entry, client)
            elif call.service == "sync_library":
                from .curator import ContentCurator

                curator = ContentCurator(hass, entry, client)
                result = await curator.async_sync_library(
                    confirm_bulk_delete=bool(call.data.get("confirm_bulk_delete", False))
                )
                failed_images = _ai_skips(result)

                if result.get("error"):
                    persistent_notification.async_create(
                        hass,
                        f"Library sync: {result['error']} ({result['added']} added, {result.get('skipped', 0)} skipped)."
                        f"{failed_images}",
                        title="Frame Curator",
                    )
                else:
                    duplicates = result["duplicates_removed"]
                    warning = f" Warning: {result['warning']}" if result.get("warning") else ""
                    persistent_notification.async_create(
                        hass,
                        f"Library sync complete: {result['added']} added, "
                        f"{result.get('skipped', 0)} skipped, "
                        f"{result['stale_removed']} stale removed, "
                        f"{duplicates} "
                        f"{'duplicate' if duplicates == 1 else 'duplicates'} removed."
                        f"{warning}{failed_images}",
                        title="Frame Curator",
                    )
            elif call.service == "purge_database":
                await client.async_purge_database()
                persistent_notification.async_create(
                    hass,
                    "Database purged successfully. Art history and local tags have been cleared.",
                    title="Frame Curator",
                )
            last_error = result.get("error") or last_error
        return {"last_error": last_error} if call.return_response else None

    def _ai_skips(result: dict) -> str:
        names = result.get("skipped_images")
        return f" Skipped after AI errors: {', '.join(names)}." if names else ""

    async def _async_tag_untagged(entry, client) -> dict:
        from .curator import ContentCurator

        result = await ContentCurator(hass, entry, client).async_tag_untagged()
        error = f" {result['error']}" if result.get("error") else ""
        persistent_notification.async_create(
            hass,
            f"Library tagging: {result['tagged']} tagged, {result['skipped']} skipped.{error}{_ai_skips(result)}",
            title="Frame Curator",
        )
        return result

    async def _async_guard_purge(call: ServiceCall) -> None:
        """Refuse a purge without confirmation, or when the export fails."""
        from .curator import ISSUE_BULK_DELETE_BLOCKED
        from .export import ExportScheduler
        from .primary_writer import PURGE_REFUSAL, enrolled_writes_required, refuse_uncovered_write

        if not call.data.get("confirm_bulk_delete", False):
            if enrolled_writes_required(hass):
                raise ServiceValidationError(f"Purge requires confirm_bulk_delete. Enrolled purge is unavailable: {PURGE_REFUSAL}")
            ir.async_create_issue(
                hass,
                DOMAIN,
                ISSUE_BULK_DELETE_BLOCKED,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_PURGE_BLOCKED,
            )
            raise ServiceValidationError(
                "Purge Database empties the library on every box. Nothing was "
                "deleted; run it again with confirm_bulk_delete enabled"
            )
        refuse_uncovered_write(hass, "Purge Database", reason=PURGE_REFUSAL)
        primary = _require_primary()
        exporter = getattr(primary, "exporter", None)
        if not isinstance(exporter, ExportScheduler):
            exporter = ExportScheduler(hass, primary)
        if await exporter.async_export() is None:
            raise ServiceValidationError(
                "The library export before the purge failed or was refused (see "
                "Repairs). Nothing was deleted"
            )
        ir.async_delete_issue(hass, DOMAIN, ISSUE_BULK_DELETE_BLOCKED)

    for service in ("process_inbox", "sync_library", "tag_untagged"):
        hass.services.async_register(DOMAIN, service, async_service_handler, supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "purge_database", async_service_handler)

    def _require_primary():
        """Return the loaded primary's state, or refuse the action."""
        library = roles.library_entry(hass)
        runtime = roles.library_runtime(hass)
        primary = getattr(runtime, "primary", None)
        if (
            library is not None and library.data.get(CONF_ROLE) == ROLE_CLIENT
        ) or primary is None:
            raise ServiceValidationError("Only available on the library primary")
        return primary

    async def async_update_tags(call: ServiceCall):
        """Edit the specified tags on one photo, or return its tags."""
        from .primary_tags import async_update_tags as update_tags

        _require_primary()
        return await update_tags(hass, roles.library_runtime(hass), **call.data)

    tag_list = vol.All([vol.All(str, vol.Length(max=1024))], vol.Length(max=50))
    hass.services.async_register(
        DOMAIN,
        "update_tags",
        async_update_tags,
        schema=vol.Schema({
            vol.Optional("name"): vol.All(str, vol.Length(min=1, max=255)),
            vol.Optional("content_id"): str,
            vol.Optional("add", default=list): tag_list,
            vol.Optional("remove", default=list): tag_list,
        }),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def async_export_now(call: ServiceCall):
        """Write the library export now; optionally past the shrink protection."""
        from .export import ExportScheduler

        primary = _require_primary()
        exporter = getattr(primary, "exporter", None)
        if not isinstance(exporter, ExportScheduler):
            exporter = ExportScheduler(hass, primary)
        path = await exporter.async_export(
            accept_shrink=bool(call.data.get("accept_export_shrink", False))
        )
        return {
            "exported": path is not None,
            "path": str(path) if path is not None else None,
        }

    hass.services.async_register(
        DOMAIN,
        "export_now",
        async_export_now,
        schema=vol.Schema({vol.Optional("accept_export_shrink", default=False): cv.boolean}),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def async_set_crop(call: ServiceCall):
        """Store a manual crop, Show whole, or reset to the AI box (primary only)."""
        from datetime import UTC, datetime

        from . import crop as crop_mod
        from . import library_db
        from .primary_crop import async_set_enrolled_crop
        from .primary_writer import refuse_uncovered_write

        primary = _require_primary()
        name = call.data["name"]
        action = call.data.get("action", "crop")
        window = call.data.get("crop")
        if action == "crop" and window is None:
            raise ServiceValidationError("set_crop needs crop: [x0, y0, x1, y1] fractions")
        if writer := getattr(primary, "writer", None):
            focus = await async_set_enrolled_crop(hass, primary, writer, name, action, window)
            if primary.exporter is not None:
                primary.exporter.async_request()
            runtime = roles.library_runtime(hass)
            if (runtime is not None and runtime.primary is primary
                    and runtime.frame_storage is not None and not runtime.retiring):
                runtime.sync.request_run()
            return {"name": name, "focus": focus}
        refuse_uncovered_write(hass, "Crop without active admission")

        def _write() -> dict | None:
            with closing(sqlite3.connect(primary.db_path)) as conn, conn:
                if conn.execute("SELECT 1 FROM local_art WHERE name = ?", (name,)).fetchone() is None:
                    raise ServiceValidationError(f"Unknown library image: {name}")
                existing = library_db.get_focus(conn, name)
                now = datetime.now(UTC).isoformat()
                if action == "reset":
                    focus = crop_mod.reset_focus(existing)
                else:
                    try:
                        focus = crop_mod.manual_focus(
                            existing, window=window, whole=action == "whole", at=now
                        )
                    except ValueError as err:
                        raise ServiceValidationError(str(err)) from err
                library_db.set_focus(conn, name, focus)
                return focus

        focus = await hass.async_add_executor_job(_write)
        # The revision bump reaches the replica (and every client) with the sync.
        runtime = roles.library_runtime(hass)
        if runtime is not None:
            runtime.sync.request_run()
        return {"name": name, "focus": focus}

    hass.services.async_register(
        DOMAIN,
        "set_crop",
        async_set_crop,
        schema=vol.Schema(
            {
                vol.Required("name"): cv.string,
                vol.Optional("action", default="crop"): vol.In(["crop", "whole", "reset"]),
                vol.Optional("crop"): vol.All(
                    [vol.Coerce(float)], vol.Length(min=4, max=4)
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    warned: set[str] = set()

    def _deprecated_restore_target(also_check_db: bool) -> None:
        """Warn once per run and raise a repair: `target` is now `check_db`."""
        if ISSUE_RESTORE_TARGET not in warned:
            warned.add(ISSUE_RESTORE_TARGET)
            _LOGGER.warning(
                "library_restore: the field 'target' is deprecated; use 'check_db'%s",
                " (both were given; check_db is used)" if also_check_db else "",
            )
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_RESTORE_TARGET,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_RESTORE_TARGET,
        )

    async def async_library_restore(call: ServiceCall):
        """Rebuild the library from an export; replace the live DB only when asked."""
        from pathlib import Path

        from .const import DB_DIR
        from .export import RESTORE_CHECK_FILE, restore_export
        from .primary_writer import WriterBlocked, enrolled_writes_required, refuse_uncovered_write
        from .replica import REPLICA_FILE

        enrolled = enrolled_writes_required(hass)
        replace_live = bool(call.data.get("replace_live", False))
        if enrolled and replace_live:
            raise WriterBlocked(
                "Live restore requires offline maintenance: stop all participants, keep a verified backup, "
                "reconcile the restored database and enroll with a fresh enrollment ID before restart"
            )
        primary = _require_primary()
        source = call.data.get("source")
        # 2.1.5: the check database is `check_db`; `target` (the 2.1.4 name,
        # easy to confuse with the action's target:) still works, deprecated.
        legacy = call.data.get("target")
        if legacy is not None:
            _deprecated_restore_target(bool(call.data.get("check_db")))
        target = call.data.get("check_db") or legacy
        if enrolled:
            from .primary_recovery import async_restore_check

            if (writer := getattr(primary, "writer", None)) is None:
                raise WriterBlocked("Restore check requires a current enrolled Primary")
            try:
                return await async_restore_check(hass, writer, source or None, target or None)
            except (ValueError, OSError, sqlite3.Error) as err:
                raise ServiceValidationError(f"Restore check failed: {err}") from err
        source = source or str(Path(primary.export_dir) / "library.json")
        default_target = hass.config.path(DB_DIR, RESTORE_CHECK_FILE)
        target = target or default_target

        def resolve_paths():
            source_path = ensure_allowed_local_path(hass, source)
            requested = Path(target).expanduser()
            parent = ensure_allowed_local_path(hass, requested.parent)
            # Resolve the parent only. An existing symlink at the requested
            # name must count as an occupied output, even if it is dangling.
            target_path = parent / requested.name
            db_dir = Path(default_target).parent.resolve()
            default_check = target_path == db_dir / RESTORE_CHECK_FILE
            output_dirs = (db_dir, Path(primary.export_dir).resolve())
            if requested.suffix != ".db" or not any(parent.is_relative_to(root) for root in output_dirs):
                raise ServiceValidationError(
                    "Restore check target must be a .db file in the Frame Curator config or export folder"
                )
            live = Path(primary.db_path).resolve()
            replica = Path(hass.config.path(DB_DIR, REPLICA_FILE)).resolve()
            if target_path in (live, replica):
                raise ServiceValidationError("The restore target must not be a live database")
            touches_media = any(
                target_path.is_relative_to(Path(root).resolve()) for root in (primary.library_dir, primary.inbox_dir)
            )
            return source_path, target_path, live, touches_media, default_check

        try:
            source_path, target_path, live, touches_media, default_check = await hass.async_add_executor_job(resolve_paths)
        except UnsafeLocalPathError as err:
            raise ServiceValidationError(str(err)) from err
        except (OSError, RuntimeError, ValueError) as err:
            raise ServiceValidationError(f"Could not resolve restore paths: {err}") from err
        args = (restore_export, source_path, target_path, primary.library_dir, live if replace_live else None, default_check)

        try:
            if not replace_live and not touches_media:
                return await hass.async_add_executor_job(*args)
            # An export folder inside a media root participates in the same
            # guard as live restore.
            from .library_guard import async_run_library_job, curator_lock

            async with curator_lock(hass):
                refuse_uncovered_write(hass, "Restore and check output")
                runtime = roles.library_runtime(hass)
                if _require_primary() is not primary or getattr(runtime, "retiring", False) is True:
                    raise ServiceValidationError("The library primary changed before restore")
                return await async_run_library_job(hass, *args)
        except ValueError as err:
            # ExportFormatError and json.JSONDecodeError.
            raise ServiceValidationError(f"Cannot restore from {source}: {err}") from err
        except (OSError, sqlite3.Error) as err:
            raise ServiceValidationError(f"Restore failed: {err}") from err

    hass.services.async_register(
        DOMAIN,
        "library_restore",
        async_library_restore,
        schema=vol.Schema(
            {
                vol.Optional("source"): cv.string,
                vol.Optional("check_db"): cv.string,
                # Deprecated alias of check_db (2.1.4 and earlier).
                vol.Optional("target"): cv.string,
                vol.Optional("replace_live", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )

    def _frame(target) -> FrameRuntime:
        frame = target.runtime.frame
        if frame is None:
            raise ServiceValidationError("The Samsung Frame playlist is not ready")
        return frame

    async def async_toggle_favorite(call: ServiceCall) -> None:
        favorite = call.data.get("favorite")
        for target in await async_resolve_action_targets(hass, call):
            frame = _frame(target)
            name = call.data.get("name") or playlist_current(frame.playlist())
            if not name:
                raise ServiceValidationError("No artwork named and the playlist is empty")
            try:
                new_state = await frame.toggle_favorite(name, favorite)
            except (sqlite3.Error, StaleGeneration) as err:
                raise HomeAssistantError(f"Could not save the favorite change: {err}") from err
            if favorite is None:
                persistent_notification.async_create(
                    hass,
                    f"{'Added to' if new_state else 'Removed from'} favorites: {name}",
                    title="Frame Curator",
                    notification_id=f"{DOMAIN}_favorite_{target.entry.entry_id}",
                )

    hass.services.async_register(
        DOMAIN,
        "toggle_favorite",
        async_toggle_favorite,
        schema=vol.Schema(
            {
                vol.Optional("name"): cv.string,
                vol.Optional("favorite"): cv.boolean,
                vol.Optional(ATTR_ENTITY_ID): vol.Any(str, list),
            }
        ),
    )

    async def async_playlist_action(call: ServiceCall) -> None:
        name = call.data.get("name")
        for target in await async_resolve_action_targets(hass, call):
            frame = _frame(target)
            try:
                if call.service == "playlist_next":
                    await frame.next()
                elif call.service == "playlist_previous":
                    await frame.previous()
                elif call.service == "playlist_shuffle":
                    await frame.shuffle()
                elif call.service == "playlist_move":
                    if "place_of" in call.data:
                        await frame.move_to(name, call.data["place_of"])
                    else:
                        await frame.move(name, call.data["index"])
                elif call.service == "playlist_play_next":
                    await frame.play_next(name)
                elif call.service == "playlist_move_to_end":
                    await frame.move_to_end(name)
                elif call.service == "show_now":
                    await frame.show_now(name)
                elif call.service == "trim_tv":
                    await frame.trim_tv()
            except ValueError as err:
                raise ServiceValidationError(str(err)) from err
            except (sqlite3.Error, StaleGeneration) as err:
                raise HomeAssistantError(f"Could not save the frame change for {call.service}: {err}") from err

    target_only = vol.Schema({vol.Optional(ATTR_ENTITY_ID): vol.Any(str, list)})
    with_name = target_only.extend({vol.Required("name"): cv.string})
    playlist_schemas = {
        "playlist_next": target_only,
        "playlist_previous": target_only,
        "playlist_shuffle": target_only,
        "trim_tv": target_only,
        "playlist_move": vol.All(
            with_name.extend(
                {
                    vol.Exclusive("index", "place"): vol.All(vol.Coerce(int), vol.Range(min=0)),
                    vol.Exclusive("place_of", "place"): cv.string,
                }
            ),
            cv.has_at_least_one_key("index", "place_of"),
        ),
        "playlist_play_next": with_name,
        "playlist_move_to_end": with_name,
        "show_now": with_name,
    }
    for service, schema in playlist_schemas.items():
        hass.services.async_register(DOMAIN, service, async_playlist_action, schema=schema)

    async def async_set_rule(call: ServiceCall):
        rule = call.data["rule"]
        link = call.data.get("saved_link", FrameRuntime.LINK_AUTO)
        targets = await async_resolve_action_targets(hass, call)

        async def apply_rule():
            error = None
            count = 0
            for target in targets:
                frame = _frame(target)
                frame_error = await frame.set_rule(rule, link=link)
                error = error or frame_error
                count += len(frame.playlist().names)
            if error:
                _LOGGER.info("set_rule: %s", error)
            return {"error": error, "count": count}

        if link not in (FrameRuntime.LINK_AUTO, FrameRuntime.LINK_KEEP):
            library = roles.library_runtime(hass)
            saved = getattr(library, "saved_rotations", None)
            if saved is None or saved.get(link) is None:
                error = "No saved rotation with that ID"
                _LOGGER.info("set_rule: %s", error)
                return {"error": error, "count": 0}
            if call.data.get("verify_saved_rule"):
                from .async_settlement import async_settle

                # Keep the saved write and the apply in order, even if a
                # replacement is waiting for this frame's writer.
                async with saved.follow_lock:
                    rotation = saved.get(link)
                    if rotation is None or rotation["rule"] != rule:
                        return {"error": "The saved rotation changed. Review it and apply again.", "count": 0}
                    return await async_settle(asyncio.create_task(apply_rule()))
        return await apply_rule()

    hass.services.async_register(
        DOMAIN,
        "set_rule",
        async_set_rule,
        schema=vol.Schema(
            {
                vol.Required("rule"): cv.string,
                # For the dashboard card: "keep" or a saved rotation's id.
                vol.Optional("saved_link"): cv.string,
                vol.Optional("verify_saved_rule"): bool,
                vol.Optional(ATTR_ENTITY_ID): vol.Any(str, list),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def async_fav_handler(call: ServiceCall) -> None:
        from .primary_writer import UNLINK_REFUSAL, refuse_uncovered_write

        refuse_uncovered_write(hass, "Direct artwork unlink", reason=UNLINK_REFUSAL)
        targets = await async_resolve_action_targets(hass, call)
        for target in targets:
            client = target.runtime.client
            if call.service == "delete_art":
                content_id = call.data.get("content_id")
                if content_id:
                    success = await client.async_delete_art(content_id)
                    if success:
                        persistent_notification.async_create(
                            hass,
                            f"Deleted 1 item ({content_id}) from library.",
                            title="Frame Curator",
                        )
                    else:
                        raise ServiceValidationError("Artwork is not a tracked local artwork or could not be deleted")

    hass.services.async_register(DOMAIN, "delete_art", async_fav_handler)


async def async_setup_entry(hass: HomeAssistant, entry: SamsungFrameConfigEntry) -> bool:
    """Set up a library entry or a frame entry."""
    from .primary_writer import ENROLLMENT_OPTION, enrolled_writes_required

    if roles.entry_kind(entry) == KIND_LIBRARY:
        from .library_runtime import async_setup_library

        if ENROLLMENT_OPTION not in entry.options and not enrolled_writes_required(hass):
            clear_adoption_paths(hass, entry)
        return await async_setup_library(hass, entry)
    frame_path = None
    library = roles.library_runtime(hass)
    if enrolled_writes_required(hass):
        from .enrolled_frames import FRAME_RUNTIME_OPTION, refuse_migration

        primary_entry = roles.library_entry(hass)
        if primary_entry is None or primary_entry.options.get(FRAME_RUNTIME_OPTION) is not True:
            raise ConfigEntryError("Frame setup is disabled while the Primary uses writer enrollment")
        refuse_migration(entry)
        if library is None or library.frame_storage is None or library.retiring or hass.is_stopping:
            raise ConfigEntryNotReady("Enrolled Frame library is not ready")
        data, options = entry.data, entry.options
        try:
            frame_path = await hass.async_add_executor_job(
                library.frame_storage.frame_path, hass, entry.entry_id,
            )
        except ServiceValidationError as err:
            raise ConfigEntryNotReady(str(err)) from err
        if (
            roles.library_runtime(hass) is not library or library.retiring or hass.is_stopping
            or entry.data is not data or entry.options is not options
        ):
            raise ConfigEntryNotReady("Enrolled Frame setup changed during preflight")
    else:
        # A v3 Frame may first need to create its own library entry.
        await migration.async_ensure_library(hass, entry)
        library = roles.library_runtime(hass)
    if library is None:
        # Library setup reloads waiting frames once it is loaded.
        raise ConfigEntryNotReady("library entry not loaded")
    setup_done = None
    try:
        if frame_path is None:
            ok = await _async_setup_frame(hass, entry)
        else:
            from .async_settlement import async_settle

            # Stop owns this setup until the outer entry setup finishes rollback.
            setup_done = asyncio.get_running_loop().create_future()
            library.frame_setups.add(setup_done)
            setup_task = asyncio.create_task(
                _async_setup_frame(hass, entry, library=library, frame_path=frame_path)
            )
            ok = await async_settle(setup_task)
            if ok:
                entry.async_on_unload(entry.add_update_listener(async_update_options))
    except BaseException as err:
        # A failed setup is never unloaded: turn its verbose logging off here.
        try:
            if isinstance(err, asyncio.CancelledError) and setup_done is not None:
                runtime = getattr(entry, "runtime_data", None)
                if runtime is not None and library.frames.get(entry.entry_id) is runtime.frame:
                    cleanup = asyncio.create_task(_async_discard_enrolled_frame(hass, entry, runtime))
                    try:
                        await async_settle(cleanup)
                    except Exception:  # noqa: BLE001 - preserve the setup cancellation
                        _LOGGER.exception("Frame %s: cleanup after cancelled setup failed", entry.title)
        finally:
            _set_verbose_logging(entry.entry_id, False)
        raise
    finally:
        if setup_done is not None:
            setup_done.set_result(None)
            library.frame_setups.discard(setup_done)
    if not ok:
        _set_verbose_logging(entry.entry_id, False)
    return ok


async def _async_current_content_id(client) -> str | None:
    """The content ID on screen, or None when the TV does not say."""
    try:
        state = await client.async_get_state()
    except Exception as err:  # noqa: BLE001 - only a cursor hint
        _LOGGER.debug("Current artwork unknown: %r", err)
        return None
    content_id = state.get("content_id") if isinstance(state, dict) else None
    return str(content_id) if content_id else None


async def _async_setup_frame(hass: HomeAssistant, entry: SamsungFrameConfigEntry, *, library=None, frame_path=None) -> bool:
    """Set up one frame (TV) entry."""
    _LOGGER.info("Setting up Frame Curator for host=%s", entry.data.get("host"))

    # Import here to avoid blocking config_flow import on package import
    from .api import AuthenticationRejectedError, SamsungFrameClient

    # Credential filters always; verbose levels only with the diagnostics_verbose option.
    _install_log_safety()
    _set_verbose_logging(entry.entry_id, bool(entry.options.get("diagnostics_verbose", False)))

    # Compatibility Patch: fix missing is_true in samsungtvws.helper
    try:
        import samsungtvws.helper as _helper

        if not hasattr(_helper, "is_true"):
            _LOGGER.debug("Patching samsungtvws.helper.is_true")
            _helper.is_true = lambda val: str(val).lower() in ("true", "1", "on", "yes")
    except Exception:
        pass

    # Ensure /config/deps is on sys.path so HA can see manually installed deps
    try:
        import os as _os
        import sys as _sys

        deps_base = hass.config.path("deps")
        candidates = [
            deps_base,
            _os.path.join(deps_base, f"lib/python{_sys.version_info.major}.{_sys.version_info.minor}/site-packages"),
        ]
        for cand in candidates:
            if _os.path.isdir(cand) and cand not in _sys.path:
                _sys.path.insert(0, cand)
                _LOGGER.debug("Added to sys.path: %s", cand)
    except Exception:  # noqa: BLE001
        pass

    # Log samsungtvws version and whether async_art is available
    try:
        import samsungtvws  # type: ignore

        ver = getattr(samsungtvws, "__version__", "unknown")
        _LOGGER.info("samsungtvws package version: %s", ver)
    except Exception as e:  # noqa: BLE001
        _LOGGER.info("samsungtvws package not importable: %r", e)

    # The inbox and library folders belong to the library primary, which
    # creates them at its own setup.

    # Initialize with the persisted ConfigEntry identity. The pairing file path
    # is retained only so an obsolete config-flow token file can be removed
    # after authenticated startup succeeds.
    host = entry.data.get("host")
    safe_host = str(host).replace("/", "_").replace(".", "_")
    token_file_path = None if frame_path else hass.config.path(f"pairing_tokens/token_{safe_host}.txt")
    client = SamsungFrameClient(hass, host, entry.data.get("token"), token_file_path=token_file_path, port=entry.data.get("port"))

    # Persist a refreshed token whenever the TV (re)issues one during normal
    # operation, so authorization stays valid across reconnects and the TV
    # stops re-prompting for access. Called from worker threads, so hop back
    # onto the event loop before touching the config entry.
    def _persist_token(new_token: str) -> None:
        def _update() -> None:
            cur = hass.config_entries.async_get_entry(entry.entry_id)
            if cur and new_token and new_token != cur.data.get("token"):
                _LOGGER.info("Persisting refreshed token for host=%s", host)
                hass.config_entries.async_update_entry(cur, data={**cur.data, "token": new_token})

        hass.loop.call_soon_threadsafe(_update)

    client.set_token_persister(_persist_token)
    client.set_resize_mode(entry.options.get(CONF_RESIZE_MODE, DEFAULT_RESIZE_MODE))
    # Uploads from these folders are library items: the frame cache, plus the
    # library folders uploads came from before the frame cache existed.
    if library is None:
        library = roles.library_runtime(hass)
    library_config = roles.library_entry(hass)
    name_dirs = [
        str(library.cache.root) if library is not None else str(CACHE_DIR),
        DEFAULT_LIBRARY_DIR,
        entry.options.get(CONF_LIBRARY_DIR),
        library_config.options.get(CONF_LIBRARY_DIR) if library_config else None,
    ]
    client.set_name_dirs(name_dirs)
    # Previews read the uploaded file from the frame cache, not the TV.
    client.set_cache_dir(library.cache.root if library is not None else CACHE_DIR)

    # Provide DB path for cleanup service (directory may not exist yet)
    try:
        if frame_path is None:
            # Preserve legacy adoption and seeding. The enrolled branch
            # never copies or migrates the authoritative database.
            await async_adopt_frame_database(hass, entry)
            clear_adoption_paths(hass, entry)
            entry_db_path, local_db_path = await async_prepare_entry_database(hass, entry.entry_id)
        else:
            entry_db_path, local_db_path = frame_path, library.primary.db_path
        client.set_db_path(entry_db_path)
        if frame_path is None:
            client.set_local_db_path(local_db_path)
            await client.async_initialize_database()
        else:
            client.set_local_db_path(local_db_path, read_only=True)
            await client.async_initialize_database(frame_only=True)
            if library.retiring or hass.is_stopping:
                raise ConfigEntryNotReady("Enrolled Frame library stopped before attachment")
    except (ConfigEntryError, ConfigEntryNotReady):
        raise
    except Exception as err:  # noqa: BLE001
        raise ConfigEntryNotReady(f"Library database initialization failed: {err}") from err
    if library is None:
        await client.async_disconnect()
        raise ConfigEntryNotReady("library entry not loaded")

    # TV faults become Repairs. Before the connect loop: it reports outcomes too.
    tv_repairs = await async_start_tv_repairs(hass, entry, client.health, told=partial(has_told, hass))
    entry.async_on_unload(tv_repairs.stop)

    # 2.1.0: the entry never waits on the TV. Validate the saved token in the
    # background (no pairing flow) and give it a short probe: an awake TV is
    # usually connected before the platforms start; an asleep one is retried
    # with back-off while the frame DB, playlist and card work without it.
    probe = {
        "active": True, "stopped": False,
        "retiring": lambda: frame_path is not None and library.retiring,
    }
    wake = asyncio.Event()
    loop_state: dict = {"task": None}

    def _start_loop():
        loop_state["task"] = entry.async_create_background_task(
            hass,
            _async_tv_connect_loop(hass, entry, client, probe, AuthenticationRejectedError, wake),
            f"frame tv connect {entry.entry_id}",
        )
        return loop_state["task"]

    connect_task = _start_loop()

    def _stop_connect_loop() -> asyncio.Task | None:
        probe["stopped"] = True
        task = loop_state["task"]
        if task is not None and not task.done():
            task.cancel()
        return task

    def _kick_connect_loop() -> None:
        """Retry the TV now, unless it already answered or reauth owns it."""
        if probe["stopped"] or client.tv_ready:
            return
        task = loop_state["task"]
        if task is not None and not task.done():
            wake.set()  # cut the back-off wait short
            return
        if task is not None and not task.cancelled() and task.result() == _CONNECT_AUTH:
            return
        wake.clear()
        _start_loop()

    try:
        await asyncio.wait({connect_task}, timeout=TV_PROBE_SECONDS)
        probe["active"] = False
        if connect_task.done() and not connect_task.cancelled() and connect_task.result() == _CONNECT_AUTH:
            raise ConfigEntryAuthFailed(f"{entry.data.get('host')} rejected the saved authentication")
        if not client.tv_ready:
            _LOGGER.info(
                "Frame %s: TV not answering; set up without it and retrying in the background",
                entry.data.get("host"),
            )
        ok = await _async_setup_frame_runtime(
            hass, entry, client, library, entry_db_path, local_db_path, name_dirs,
            stop_connect=_stop_connect_loop, enrolled=frame_path is not None,
        )
    except BaseException:
        _stop_connect_loop()
        if frame_path is not None:
            await _async_reset_tv(client, close=True)
            await client.async_disconnect()
        raise
    entry.runtime_data.kick_tv_connect = _kick_connect_loop
    if frame_path is None:
        def _cancel_connect_on_unload() -> None:
            _stop_connect_loop()

        entry.async_on_unload(_cancel_connect_on_unload)
        # Enrolled unload already stops Art Mode in _async_quiesce_frame.
        from .art_mode_on import abort_art_mode_on

        entry.async_on_unload(partial(abort_art_mode_on, entry.runtime_data))
    return ok


# The background TV connection (see _async_setup_frame). The back-off is
# capped at 90 s (2.1.0): once the TV wakes, ticks, fill and the TV entities
# come back within about a minute and a half. Frequent retries are safe: each
# attempt first waits for the TV's REST endpoint to report it powered on
# (_async_wait_for_awake_tv), so an asleep TV never gets a websocket and never
# shows the pairing dialog.
TV_PROBE_SECONDS = 8
TV_RECONNECT_DELAYS = (15, 30, 60, 90)
_CONNECT_OK = "connected"
_CONNECT_AUTH = "auth"


async def _async_tv_connect_loop(hass, entry, client, probe, auth_error, wake=None) -> str:
    """Finish the startup handshake whenever the TV answers.

    Retries with back-off (the last delay repeats). On success it persists a
    refreshed token and wakes the frame (fill and trim); the client tells the
    TV-backed entities itself. A rejected token starts the reauth flow, or,
    during the setup probe, lets setup raise ConfigEntryAuthFailed.
    """
    attempt = 0
    while True:
        if probe.get("retiring", lambda: False)():
            return "stopped"
        try:
            await client.async_connect_and_pair()
        except auth_error as err:
            _LOGGER.debug("Frame %s: saved token rejected: %r", client.host, err)
            if not probe["active"] and not probe.get("retiring", lambda: False)():
                entry.async_start_reauth(hass)
            return _CONNECT_AUTH
        except Exception as err:  # noqa: BLE001 - asleep or off the network
            _LOGGER.debug("Frame %s: TV not answering: %r", client.host, err)
        else:
            if probe.get("retiring", lambda: False)():
                return "stopped"
            if client.token and client.token != entry.data.get("token"):
                _LOGGER.info("Token updated for host=%s; persisting", entry.data.get("host"))
                hass.config_entries.async_update_entry(entry, data={**entry.data, "token": client.token})
            runtime = getattr(entry, "runtime_data", None)
            if runtime is not None and runtime.frame is not None:
                runtime.frame.request_fill()
            _LOGGER.info("Frame %s: TV connected", client.host)
            return _CONNECT_OK
        delay = TV_RECONNECT_DELAYS[min(attempt, len(TV_RECONNECT_DELAYS) - 1)]
        attempt += 1
        if wake is None:
            await asyncio.sleep(delay)
            continue
        # A kick (Reset TV connection, set_artmode) ends the wait early and
        # starts the back-off again from the shortest delay.
        try:
            await asyncio.wait_for(wake.wait(), delay)
            attempt = 0
        except TimeoutError:
            pass
        wake.clear()


async def _async_setup_frame_runtime(
    hass, entry, client, library, entry_db_path, local_db_path, name_dirs, *,
    stop_connect=None, enrolled=False,
) -> bool:
    """The TV-independent part of frame setup: runtime, Art Mode poll, platforms."""
    if entry.data.get(migration.CONF_MIGRATE_FRAME_DATA):
        # Once, before the playlist loads: the v3 selection becomes the playlist.
        # The on-screen item is only a cursor hint; it is not asked while asleep.
        await migration.async_migrate_frame_data(
            hass,
            entry,
            frame_db=entry_db_path,
            library_db=library.primary.db_path if library.primary is not None else local_db_path,
            current_content_id=(
                await _async_current_content_id(client) if client.tv_ready else None
            ),
            name_dirs=name_dirs,
        )
    # Load before registering: the sync must never see an unloaded (empty)
    # playlist, or its needed set would evict this frame's cache window.
    frame = FrameRuntime(hass, entry, client, library, entry_db_path)
    frame.set_windows(windows_from_options(entry.options))
    try:
        await frame.async_load()

        def register() -> bool:
            if enrolled and (library.retiring or hass.is_stopping):
                return False
            entry.runtime_data = SamsungFrameRuntimeData(client=client, frame=frame, stop_tv_connect=stop_connect)
            library.register_frame(entry.entry_id, frame)
            return True

        attached = await library.sync.async_attach_frame(frame, register) if enrolled else register()
    except Exception as err:  # noqa: BLE001
        await client.async_disconnect()
        raise ConfigEntryNotReady(f"Frame playlist could not be loaded: {err}") from err
    if not attached:
        await frame.async_shutdown()
        raise ConfigEntryNotReady("Enrolled Frame library stopped before attachment")
    try:
        _remove_superseded_entities(hass, entry)
        # 3.1, once: entity IDs follow the new names before the platforms add
        # them. Inside the try: a failure must not leave the frame registered.
        await async_migrate_entity_ids(hass, entry)
        # 3.3.0: rotation counts seen time from the Art Mode poll. The frame
        # owns the poll and listens before the platforms start, so the first
        # refresh is counted and the rotation works with the entities disabled.
        from .media_player import ensure_art_coordinator

        frame.attach_poll(ensure_art_coordinator(hass, entry))

        # HA may stop without unloading the entry: save the seen time then too.
        async def _save_seen_on_stop(_event) -> None:
            await frame.async_save_seen()

        if not enrolled:
            entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _save_seen_on_stop))
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        if enrolled:
            try:
                await _async_discard_enrolled_frame(hass, entry, entry.runtime_data)
            except Exception:  # noqa: BLE001 - preserve the setup error
                _LOGGER.exception("Could not clean up Frame %s after setup failed", entry.title)
        else:
            library.unregister_frame(entry.entry_id)
            try:
                await frame.async_shutdown()
                await client.async_disconnect()
            finally:
                entry.runtime_data = None
        raise
    # The cache window follows this frame from now on.
    library.sync.request_run()
    # 2.1.0: a handshake that finished after the probe but before runtime.frame
    # existed skipped the connect loop's fill; fill now (requests coalesce).
    if getattr(client, "tv_ready", False) is True and getattr(library, "retiring", False) is not True:
        frame.request_fill()

    # Register update listener to reload entry when options change
    if not enrolled:
        entry.async_on_unload(entry.add_update_listener(async_update_options))

    return True


async def async_update_options(hass: HomeAssistant, entry: SamsungFrameConfigEntry) -> None:
    """Update options."""
    # Check if we need a full reload (e.g. if non-slideshow options changed)
    # For now, we assume most option changes are slideshow related and can be hot-reloaded.
    # If connection-critical options were in 'options', we would check them here.

    # Re-apply runtime client preferences
    _set_verbose_logging(entry.entry_id, bool(entry.options.get("diagnostics_verbose", False)))

    runtime = entry.runtime_data
    if runtime is None:
        return
    runtime.client.set_resize_mode(entry.options.get(CONF_RESIZE_MODE, DEFAULT_RESIZE_MODE))

    # Window sizes apply in place (a no-op when the entity already applied them).
    if runtime.frame is not None:
        runtime.frame.apply_windows(windows_from_options(entry.options))

    # 3.3.0: rotation reads the interval and Rotation on/off at every poll;
    # telling it starts a session when Rotation goes on, and updates the sensor.
    if runtime.frame is not None:
        runtime.frame.rotation_options_changed()

    # We do NOT request a config entry reload, which prevents the "unavailable" blip.
    # Note: If you add options that require restart (like mac address), handle them here.


async def _async_reset_tv(client, *, close: bool) -> None:
    """Abort the client's in-flight TV operations; never fails an unload."""
    reset = getattr(client, "async_reset_connection", None)
    if not callable(reset):
        return
    try:
        await reset(close=close)
    except Exception:  # noqa: BLE001 - unload must go on
        _LOGGER.debug("TV connection reset during unload failed", exc_info=True)


async def _async_quiesce_frame(runtime) -> None:
    """Stop one enrolled Frame once, even if its own entry unloads concurrently."""
    from .art_mode_on import abort_art_mode_on
    from .async_settlement import async_settle

    connect_task = runtime.stop_tv_connect() if runtime.stop_tv_connect else None
    if runtime.stop_task is None:
        async def stop():
            abort_art_mode_on(runtime)
            await _async_reset_tv(runtime.client, close=True)
            if connect_task is not None:
                await asyncio.gather(connect_task, return_exceptions=True)
            await runtime.frame.async_shutdown()
            await runtime.client.async_disconnect()

        runtime.stop_task = asyncio.create_task(stop())
    await async_settle(runtime.stop_task)


async def _async_discard_enrolled_frame(hass, entry, runtime) -> None:
    """Undo Frame registration and platform setup after failure or cancellation."""
    runtime.frame.library.unregister_frame(entry.entry_id)
    try:
        await _async_quiesce_frame(runtime)
    finally:
        try:
            if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
                _LOGGER.error("Could not unload Frame %s platforms after setup failed", entry.title)
        finally:
            entry.runtime_data = None


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clear the entry's Repairs even if setup never completed."""
    if roles.entry_kind(entry) == KIND_LIBRARY:
        from .library_runtime import async_delete_cache_issue
        from .source_health import async_clear_source_issues

        async_delete_cache_issue(hass)
        async_clear_source_issues(hass)
    else:
        await async_remove_tv_repairs(hass, entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SamsungFrameConfigEntry) -> bool:
    """Unload a library entry or a frame entry."""
    if roles.entry_kind(entry) == KIND_LIBRARY:
        from .library_runtime import async_unload_library

        return await async_unload_library(hass, entry)

    _LOGGER.info("Unloading Frame Curator")
    _set_verbose_logging(entry.entry_id, False)

    from .enrolled_frames import frame_storage_for

    runtime = entry.runtime_data
    if runtime.frame is not None and frame_storage_for(runtime.frame.library) is not None:
        if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
            return False
        await _async_quiesce_frame(runtime)
        runtime.frame.library.unregister_frame(entry.entry_id)
        entry.runtime_data = None
        return True
    if runtime.stop_tv_connect:
        runtime.stop_tv_connect()
    # A stuck TV worker must not hang the unload (or a reload): abort every
    # in-flight operation first (bounded, about 1 s) ...
    await _async_reset_tv(runtime.client, close=False)
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        # ... and once the entities are gone, refuse new operations too.
        await _async_reset_tv(runtime.client, close=True)
        try:
            frame = runtime.frame
            if frame is not None:
                frame.library.unregister_frame(entry.entry_id)
                await frame.async_shutdown()
            await runtime.client.async_disconnect()
        finally:
            entry.runtime_data = None

    return unload_ok
