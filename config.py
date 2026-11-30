"""Runtime configuration, read once and shared by every module.

Importing this has no filesystem side effects — call ensure_directories() for that.
"""

import os

from dotenv import load_dotenv

load_dotenv()

_BASE = os.path.dirname(os.path.abspath(__file__))


def _path(env_name: str, *default_parts: str) -> str:
    """Absolute path from *env_name*, else a project-relative default.

    Always absolute — cleanup compares against these to decide when to stop
    deleting directories.
    """
    raw = os.getenv(env_name, "").strip()
    return os.path.abspath(raw) if raw else os.path.join(_BASE, *default_parts)


def _int(env_name: str, default: int) -> int:
    """Int from *env_name*; a typo in .env falls back instead of failing startup."""
    raw = os.getenv(env_name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


# ── Paths ───────────────────────────────────────────────────────────────
DB_PATH = _path("DiscordVoiceDatabase_DB_PATH", "data", "database.db")
RECORDINGS_PATH = _path("DiscordVoiceDatabase_RECORDINGS_PATH", "recordings")
CLIPS_PATH = _path("DiscordVoiceDatabase_CLIPS_PATH", "clips")
LOGS_PATH = os.path.join(_BASE, "logs")
SCHEMA_PATH = os.path.join(_BASE, "database", "schema.sql")

ASSETS_PATH = os.path.join(_BASE, "assets")
CHIME_START = os.path.join(ASSETS_PATH, "chimes", "start.wav")
CHIME_END = os.path.join(ASSETS_PATH, "chimes", "end.wav")

# ── Bot identity ────────────────────────────────────────────────────────
TOKEN = os.getenv("DiscordVoiceDatabase_TOKEN", "").strip()
VERSION = os.getenv("DiscordVoiceDatabase_VERSION", "1.0.1")
PREFIX = os.getenv("DiscordVoiceDatabase_PREFIX", "!")
INVITE_LINK = os.getenv("DiscordVoiceDatabase_INVITE_LINK", "")

_role_id_str = os.getenv("DiscordVoiceDatabase_ROLE_ID", "").strip()
REQUIRED_ROLE_ID: int | None = int(_role_id_str) if _role_id_str else None

# ── Recording / retention ───────────────────────────────────────────────
RETENTION_DAYS = _int("DiscordVoiceDatabase_RETENTION_DAYS", 7)

# Unprefixed WHISPER_MODEL still honoured for existing deployments.
WHISPER_MODEL = (
    os.getenv("DiscordVoiceDatabase_WHISPER_MODEL")
    or os.getenv("WHISPER_MODEL")
    or "tiny"
)

# Console only — the rotating log file always keeps DEBUG.
CONSOLE_LOG_LEVEL = os.getenv("DiscordVoiceDatabase_LOG_LEVEL", "INFO").strip().upper()

# ── Queue bounds ────────────────────────────────────────────────────────
# A full queue blocks its producer, so a slow stage applies backpressure
# instead of growing without limit.
REMUX_QUEUE_MAXSIZE = _int("DiscordVoiceDatabase_REMUX_QUEUE_MAX", 200)
TRANSCRIBE_QUEUE_MAXSIZE = _int("DiscordVoiceDatabase_TRANSCRIBE_QUEUE_MAX", 500)


def ensure_directories() -> None:
    """Create the writable directories the bot needs."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    os.makedirs(RECORDINGS_PATH, exist_ok=True)
    os.makedirs(CLIPS_PATH, exist_ok=True)
    os.makedirs(LOGS_PATH, exist_ok=True)
