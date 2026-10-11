import os

from dotenv import load_dotenv


# backend/ lives one level below the project root.
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

load_dotenv(os.path.join(BASE_DIR, ".env"))


def env_int(name, default):

    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def env_float(name, default):

    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------
# PATHS
# --------------------------------------------------

DATA_DIR = os.getenv("DATA_DIR", os.path.join(BASE_DIR, "data"))

DATABASE_PATH = os.getenv("DATABASE_PATH", os.path.join(DATA_DIR, "research.db"))

UPLOAD_DIR = os.getenv("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))

MODELS_DIR = os.getenv("MODELS_DIR", os.path.join(BASE_DIR, "models"))


# --------------------------------------------------
# SERVER
# --------------------------------------------------

# 0.0.0.0 lets the other editors on the network reach one central instance.
HOST = os.getenv("HOST", "127.0.0.1")

PORT = env_int("PORT", 5000)

# Running on Railway (it sets these variables on every service).
HOSTED = any(os.getenv(name) for name in ("RAILWAY_ENVIRONMENT_NAME", "RAILWAY_PROJECT_ID"))

# Signs the sign-in cookies. Must be a long random value on a public server.
DEV_SECRET_KEY = "then-and-now-research"

SECRET_KEY = os.getenv("SECRET_KEY", DEV_SECRET_KEY)

if HOSTED and (SECRET_KEY == DEV_SECRET_KEY or len(SECRET_KEY) < 32):
    raise RuntimeError(
        "Set SECRET_KEY to a long random value (32+ characters) in the Railway variables "
        "before going live - it protects the editors' sign-in cookies."
    )

# Only send the sign-in cookie over HTTPS. Railway always serves HTTPS.
SECURE_COOKIES = os.getenv("SECURE_COOKIES", "1" if HOSTED else "0") == "1"


# --------------------------------------------------
# SEARXNG
# --------------------------------------------------

SEARXNG_URL = os.getenv("SEARXNG_URL", "http://localhost:8080/search")

SEARXNG_TIMEOUT = env_float("SEARXNG_TIMEOUT", 40)

# Pause between two requests to the same engine. Google / Bing
# suspend a SearXNG instance that fires requests back to back.
ENGINE_MIN_INTERVAL = env_float("ENGINE_MIN_INTERVAL", 1.5)


# --------------------------------------------------
# RESEARCH DEFAULTS (every project can override these)
# --------------------------------------------------

DEFAULT_IMAGES_PER_SOURCE = 20

DEFAULT_MIN_WIDTH = 300

DEFAULT_MIN_HEIGHT = 300

DEFAULT_QUERIES_PER_INTENT = 3

# Search results younger than this are reused instead of searching again.
DEFAULT_CACHE_DAYS = env_int("CACHE_DAYS", 7)

# "Now" photos go stale faster than character stills.
CURRENT_CACHE_DAYS = env_int("CURRENT_CACHE_DAYS", 2)

# Threads fetching thumbnails for fingerprints / face checks.
FINGERPRINT_WORKERS = env_int("FINGERPRINT_WORKERS", 12)

# Research jobs that may run at the same time, for every editor and both
# research modes together. The rest wait in one queue, oldest first.
MAX_ACTIVE_JOBS = max(1, env_int("MAX_ACTIVE_JOBS", 1))


# --------------------------------------------------
# AI SCRIPT ANALYSIS (optional)
# --------------------------------------------------

CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5")


def llm_available():
    """AI analysis is used only when an Anthropic key is configured."""

    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))
