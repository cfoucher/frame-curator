"""Constants for Frame Curator integration."""

DOMAIN = "frame_curator"

# Integration-specific keys
CONF_DUID = "duid"
CONF_IP_CONTROL_PORT = "ip_control_port"
CONF_IP_CONTROL_TOKEN = "ip_control_token"
DATA_CLIENT = "client"
DATA_REAUTH_CONNECTION = "reauth_connection"
REAUTH_CONNECTION_IP_CONTROL = "ip_control"

# Entry kinds and library roles. Every entry of this domain is either the
# one library entry (role primary or client) or a frame entry (one per TV).
CONF_KIND = "kind"
KIND_LIBRARY = "library"
KIND_FRAME = "frame"
LIBRARY_UNIQUE_ID = "library"
CONF_ROLE = "role"
ROLE_PRIMARY = "primary"
ROLE_CLIENT = "client"
# Client: where the primary's share API is, and this box's key for it.
CONF_SOURCE_URL = "source_url"
CONF_SOURCE_KEY = "source_key"
# Primary: the loopback key the library entry creates and never shows.
CONF_INTERNAL_KEY = "internal_key"
INTERNAL_KEY_NAME = "This Home Assistant"
# Primary: the lowest client version it supports, sent with every library reply.
# Raise it only in a release that breaks older clients.
MIN_CLIENT_VERSION = "4.8.0"
MIN_CLIENT_HEADER = "X-Frame-Curator-Min-Client"
CONF_CACHE_CAP_GB = "cache_cap_gb"
DEFAULT_CACHE_CAP_GB = 4
DEFAULT_THUMB_CAP_MB = 400
CONF_SYNC_INTERVAL = "sync_interval_min"
DEFAULT_SYNC_INTERVAL_MIN = 15
CONF_CLIENT_KEYS = "client_keys"
# Library entry option: the notify actions ("notify.<name>") that get problem messages.
CONF_NOTIFY_ACTIONS = "notify_actions"
# Library entry option: True sends a message with the number of new photos.
CONF_NOTIFY_PHOTOS = "notify_photos"
CONF_NOTIFY_PHOTO_TAGS = "notify_photo_tags"
# Library entry option: send messages about TV faults too (off by default).
CONF_NOTIFY_TV_FAULTS = "notify_tv_faults"
# Missing means on, 22:00 to 08:00. Times are "HH:MM:SS".
CONF_NOTIFY_QUIET_HOURS = "notify_quiet_hours"
CONF_NOTIFY_QUIET_START = "notify_quiet_start"
CONF_NOTIFY_QUIET_END = "notify_quiet_end"
CONF_EXPORT_DIR = "export_dir"
CONF_THUMBS_DIR = "thumbs_dir"
DEFAULT_LOOPBACK_PORT = 8123
# Frame prefetch windows (frame entry options).
CONF_TV_WINDOW = "tv_window"
CONF_HA_WINDOW = "ha_window"
DEFAULT_TV_WINDOW = 15
DEFAULT_HA_WINDOW = 15
MAX_TV_WINDOW = 50
MAX_HA_WINDOW = 100

# Pairing / methods / results aligned with official approach
METHOD_WEBSOCKET = "websocket"
METHOD_ENCRYPTED = "encrypted"

WEBSOCKET_SSL_PORT = 8002
WEBSOCKET_NO_SSL_PORT = 8001
WEBSOCKET_PORTS = (WEBSOCKET_SSL_PORT, WEBSOCKET_NO_SSL_PORT)
ENCRYPTED_WEBSOCKET_PORT = 8000

# Timeouts aligned with official integration semantics
TIMEOUT_REQUEST = 31
TIMEOUT_WEBSOCKET = 5

RESULT_AUTH_MISSING = "auth_missing"
RESULT_SUCCESS = "success"
RESULT_CANNOT_CONNECT = "cannot_connect"
RESULT_NOT_SUPPORTED = "not_supported"
RESULT_INVALID_PIN = "invalid_pin"

# Defaults / misc
CLIENT_NAME = "Frame Curator"
PAIRING_TOKENS_DIR = "pairing_tokens"

# Optional fields when using encrypted pairing
CONF_SESSION_ID = "session_id"

# Director/DB paths
DB_DIR = "frame_curator"
DB_FILE = "art_library.db"

# 3.0.0 clean break from the 2.x domain. Only these constants name it: the
# config flow refuses to run beside 2.x entries, the library and frame data
# are adopted (copied) from the 2.x folder, and the 2.x card resource and
# repair issues are removed. Nothing else answers to the old names.
LEGACY_DOMAIN = "samsung_frame_art_director"
LEGACY_DB_DIR = "samsung_frame_director"
LEGACY_CARD_URL_PATH = "/samsung_frame_art_director/frame-art-browser.js"

# Adoption keys (config flow and entry data).
CONF_ADOPT_LEGACY_LIBRARY = "adopt_legacy_library"
CONF_ADOPT_FRAME_DB = "adopt_frame_db"
CONF_ADOPTED = "adopted"
CONF_ADOPTED_FROM = "adopted_from"
CONF_ADOPTED_ROWS = "adopted_rows"
# 3.1: the adopted 2.x frame database's old entry ID, kept when its path is
# cleared so the config flow still knows that database is taken.
CONF_ADOPTED_FRAME_ID = "adopted_frame_id"

# 3.1: set in a frame entry's data once its entity IDs follow the 3.1 names.
CONF_ENTITY_IDS_V31 = "entity_ids_v31"

# Slideshow constants
CONF_SLIDESHOW_INTERVAL = "slideshow_interval"
CONF_SLIDESHOW_ENABLED = "slideshow_enabled"
# Preconfigured default so enabling the slideshow is a single tap.
DEFAULT_SLIDESHOW_INTERVAL = 15
# The dashboard presets for CONF_SLIDESHOW_INTERVAL (minutes) live in the
# card's frame-curator-interval-row (INTERVAL_PRESETS in frame-curator-card.js).
CONF_GEMINI_API_KEY = "gemini_api_key"
CONF_OPENAI_API_KEY = "openai_api_key"
CONF_ANTHROPIC_API_KEY = "anthropic_api_key"
CONF_AI_PROVIDER = "ai_provider"
# 2.0.4: find a subject box for existing non-16:9 images in the background
# (library primary; needs a provider that supports it, i.e. Gemini).
CONF_FOCUS_BACKFILL = "focus_backfill"
DEFAULT_FOCUS_BACKFILL = True
CONF_AI_MODEL = "ai_model"  # Legacy shared override; read for migration only.
CONF_GEMINI_MODEL = "gemini_model"
CONF_OPENAI_MODEL = "openai_model"
CONF_ANTHROPIC_MODEL = "anthropic_model"
CONF_MATTE_ENABLED = "matte_enabled"

# AI vision providers used for auto-tagging
AI_PROVIDER_GEMINI = "gemini"
AI_PROVIDER_NONE = "none"
AI_PROVIDER_OPENAI = "openai"
AI_PROVIDER_ANTHROPIC = "anthropic"

# Default models per provider. gemini-2.0-flash is being shut down (2026-06-01),
# so default to a current model; users can override via the AI Model option.
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_OPENAI_MODEL = "gpt-4.1-mini"
DEFAULT_ANTHROPIC_MODEL = "claude-haiku-5-5"

# Filesystem folders (configurable; these are the defaults)
CONF_INBOX_DIR = "inbox_dir"
CONF_INBOX_COORDINATION_DIR = "inbox_coordination_dir"
CONF_LIBRARY_DIR = "library_dir"
DEFAULT_INBOX_DIR = "/media/frame/inbox"
DEFAULT_LIBRARY_DIR = "/media/frame/library"

# Art-mode setting entities (brightness/color-temp/motion/auto-brightness).
# Enabled by default; users can turn them off if their TV/firmware rejects them.
CONF_ENABLE_ART_SETTINGS = "enable_art_mode_settings"
DEFAULT_ENABLE_ART_SETTINGS = True

# Image preprocessing
CONF_RESIZE_MODE = "resize_mode"
RESIZE_MODE_CROP = "crop"   # Center Crop: scale-to-fill then center-crop (may trim edges)
RESIZE_MODE_FIT = "fit"     # Fit Black: scale-to-fit then black bars (whole image)
# Smart (2.1.3): always fill with the best 16:9 crop (manual crop, AI box,
# else centre); never blurs on its own. A manual "Show whole" still applies.
RESIZE_MODE_SMART = "smart"
# Fit Blurred (2.1.3): every non-16:9 image whole, with blurred, darkened sides.
RESIZE_MODE_BLUR = "blur"
RESIZE_MODES = (RESIZE_MODE_SMART, RESIZE_MODE_CROP, RESIZE_MODE_FIT, RESIZE_MODE_BLUR)
DEFAULT_RESIZE_MODE = RESIZE_MODE_SMART

# Matte (the digital passe-partout border the Frame draws around art).
# A matte id is "{style}_{color}" (e.g. "shadowbox_polar"), or "none".
# Values vary by model/firmware; these are the documented supersets.
CONF_MATTE_STYLE = "matte_style"
CONF_MATTE_COLOR = "matte_color"

MATTE_STYLE_NONE = "none"
MATTE_STYLES = [
    MATTE_STYLE_NONE,
    "modernthin",
    "modern",
    "modernwide",
    "flexible",
    "shadowbox",
    "panoramic",
    "triptych",
    "mix",
    "squares",
]
MATTE_COLORS = [
    "black",
    "neutral",
    "antique",
    "warm",
    "polar",
    "sand",
    "seafoam",
    "sage",
    "burgandy",
    "navy",
    "apricot",
    "byzantine",
    "lavender",
    "redorange",
    "skyblue",
    "turquoise",
]
DEFAULT_MATTE_STYLE = "shadowbox"
DEFAULT_MATTE_COLOR = "polar"

# Art-mode motion-timer options (minutes, or "off") supported by the TV API.
ART_MOTION_TIMER_OPTIONS = ["off", "5", "15", "30", "60", "120", "240"]


def resolve_matte(options) -> str:
    """Resolve the configured matte id from entry options.

    Returns a matte id like ``"shadowbox_polar"`` or ``"none"``. Mattes are
    ``"{style}_{color}"``. Installs configured before the style/color pickers
    existed only had the on/off ``matte_enabled`` switch, so fall back to a
    sensible default matte when that legacy flag is set.
    """
    style = options.get(CONF_MATTE_STYLE)
    if style is None:
        # Legacy: only the boolean matte_enabled switch existed.
        if options.get(CONF_MATTE_ENABLED):
            return f"{DEFAULT_MATTE_STYLE}_{DEFAULT_MATTE_COLOR}"
        return "none"
    if not style or style == MATTE_STYLE_NONE:
        return "none"
    color = options.get(CONF_MATTE_COLOR) or DEFAULT_MATTE_COLOR
    return f"{style}_{color}"


# Mass-loss thresholds shared by sync_library's delete guard and the export:
# more than this many rows, or more than this fraction, needs confirmation.
BULK_DELETE_MAX_ROWS = 20
BULK_DELETE_MAX_FRACTION = 0.05
