"""Constants for Samsung Frame Art Director integration."""

import re

DOMAIN = "samsung_frame_art_director"

# Integration-specific keys
CONF_DUID = "duid"
CONF_IP_CONTROL_PORT = "ip_control_port"
CONF_IP_CONTROL_TOKEN = "ip_control_token"
DATA_CLIENT = "client"
DATA_REAUTH_CONNECTION = "reauth_connection"
REAUTH_CONNECTION_IP_CONTROL = "ip_control"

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
CLIENT_NAME = "Home Assistant Art Director"
PAIRING_TOKENS_DIR = "pairing_tokens"

# Optional fields when using encrypted pairing
CONF_SESSION_ID = "session_id"

# Director/DB paths
DB_DIR = "samsung_frame_director"
DB_FILE = "art_library.db"

# Cleanup defaults
# A picture is about 2.5 MB. Below the number in use, each round would delete and copy them all again.
DEFAULT_CLEANUP_MAX_ITEMS = 150
DEFAULT_CLEANUP_PRESERVE_CURRENT = True
DEFAULT_CLEANUP_ONLY_INTEGRATION_MANAGED = True
DEFAULT_CLEANUP_DRY_RUN = False

# Slideshow constants
CONF_SLIDESHOW_INTERVAL = "slideshow_interval"
CONF_SLIDESHOW_SOURCE_PATH = "slideshow_source_dir"  # Legacy, kept for folder path default
CONF_SLIDESHOW_ENABLED = "slideshow_enabled"
CONF_SLIDESHOW_SOURCE_TYPE = "slideshow_source_type"
CONF_SLIDESHOW_FILTER = "slideshow_filter"
# Preconfigured default so enabling the slideshow is a single tap.
DEFAULT_SLIDESHOW_INTERVAL = 15
CONF_GEMINI_API_KEY = "gemini_api_key"
CONF_OPENAI_API_KEY = "openai_api_key"
CONF_ANTHROPIC_API_KEY = "anthropic_api_key"
CONF_AI_PROVIDER = "ai_provider"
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

SLIDESHOW_SOURCE_FOLDER = "folder"
SLIDESHOW_SOURCE_TAGS = "Tags"
SLIDESHOW_SOURCE_LIBRARY = "All Library"

# Filesystem folders (configurable; these are the defaults)
CONF_INBOX_DIR = "inbox_dir"
CONF_LIBRARY_DIR = "library_dir"
DEFAULT_INBOX_DIR = "/media/frame/inbox"
DEFAULT_LIBRARY_DIR = "/media/frame/library"

# Art-mode setting entities (brightness/color-temp/motion/auto-brightness).
# Enabled by default; users can turn them off if their TV/firmware rejects them.
CONF_ENABLE_ART_SETTINGS = "enable_art_mode_settings"
DEFAULT_ENABLE_ART_SETTINGS = True

# Framing of photos shown from the library folder
CONF_MOUNT_COLOR = "mount_color"
CONF_MOUNT_CUSTOM = "mount_custom_color"
CONF_PAIR_PORTRAITS = "pair_portraits"  # Replaced by the setting below
CONF_PORTRAITS_TOGETHER = "portraits_together"
PORTRAITS_TOGETHER_OPTIONS = ["1", "2", "3"]
DEFAULT_PORTRAITS_TOGETHER = "3"
CONF_PHOTOS_EACH_DAY = "photos_each_day"
PHOTOS_EACH_DAY_ALL = "All"
PHOTOS_EACH_DAY_OPTIONS = [PHOTOS_EACH_DAY_ALL, "50", "100", "200", "400"]
CONF_NEW_PHOTO_ON_ART_MODE = "new_photo_on_art_mode"
DEFAULT_NEW_PHOTO_ON_ART_MODE = True
CONF_CHANGE_TIMES = "change_times"
# One or more 24-hour times separated by commas, or blank for none.
CHANGE_TIMES_PATTERN = r"^\s*((([01]?\d|2[0-3]):[0-5]\d)(\s*,\s*([01]?\d|2[0-3]):[0-5]\d)*)?\s*$"
# Ready-made choices, so nobody has to type a number or a time.
CHOICE_NEVER = "Never"
CHOICE_NO_TIME = "No set time"
INTERVAL_MINUTES = (0.5, 1, 3, 5, 10, 15, 30, 60, 120, 240, 480, 720, 1440)
# What the TV answers when art is on.
ART_MODE_ON = ("on", "true", "1")
# Art Mode can flicker on while a TV is being switched on or off.
ART_MODE_SETTLE_SECONDS = 10
# Handshakes an awake TV may leave hanging before the user is asked to approve it.
UNANSWERED_LIMIT = 3


def signal_tv_changed(entry_id: str) -> str:
    """Return the signal sent when the TV comes within reach, or goes."""
    return f"{DOMAIN}_{entry_id}_tv_changed"

# Image preprocessing
CONF_RESIZE_MODE = "resize_mode"
RESIZE_MODE_CROP = "crop"   # scale-to-fill then center-crop (default; may trim edges)
RESIZE_MODE_FIT = "fit"     # scale-to-fit then pad (letterbox; preserves whole image)
DEFAULT_RESIZE_MODE = RESIZE_MODE_CROP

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


def parse_change_times(value: str | None) -> list[tuple[int, int]]:
    """Return the sorted (hour, minute) pairs in a "08:00, 18:30" setting."""
    if not value or not re.fullmatch(CHANGE_TIMES_PATTERN, value):
        return []
    found = (part.strip().split(":") for part in value.split(",") if part.strip())
    return sorted({(int(hour), int(minute)) for hour, minute in found})


def interval_label(minutes: float) -> str:
    """Return minutes as people say them, such as "2 hours"."""
    if minutes < 1:
        return f"{round(minutes * 60)} seconds"
    if minutes == 1440:
        return "1 day"
    count, unit = (minutes // 60, "hour") if minutes % 60 == 0 else (minutes, "minute")
    return f"{count} {unit}{'' if count == 1 else 's'}"


def portraits_together(options) -> str:
    """Return how many portraits share a screen, honouring the older switch."""
    chosen = options.get(CONF_PORTRAITS_TOGETHER)
    if chosen in PORTRAITS_TOGETHER_OPTIONS:
        return chosen
    return "1" if options.get(CONF_PAIR_PORTRAITS) is False else DEFAULT_PORTRAITS_TOGETHER


def photos_each_day(options) -> str:
    """Return how many photos take part each day."""
    chosen = options.get(CONF_PHOTOS_EACH_DAY)
    return chosen if chosen in PHOTOS_EACH_DAY_OPTIONS else PHOTOS_EACH_DAY_ALL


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

