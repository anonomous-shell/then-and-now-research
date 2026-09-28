"""
Thin client for a self-hosted SearXNG instance.

Every image source in the app ends up here: one request asks one
SearXNG engine ("google images", "pinterest"...) for one query,
paging until the requested number of images is reached.
"""

import re
import threading
import time
from urllib.parse import urljoin

import requests

from config import ENGINE_MIN_INTERVAL, HOSTED, SEARXNG_TIMEOUT, SEARXNG_URL


# Messages SearXNG reports when an engine blocks or suspends us.
# Further requests to that engine are pointless for a while.
BLOCKED_PATTERN = re.compile(
    r"captcha|suspended|access denied|too many requests|forbidden",
    flags=re.IGNORECASE
)

MAX_PAGES = 10


class EngineBlocked(Exception):
    """The engine refused the request (CAPTCHA, rate limit, suspension)."""


class SearxngUnavailable(Exception):
    """SearXNG itself cannot be reached (container or Docker stopped)."""


# --------------------------------------------------
# PER-ENGINE PACING
# --------------------------------------------------
#
# Different engines are searched in parallel, but requests to the
# same engine are serialised and spaced out.

_engine_locks = {}
_engine_last_request = {}
_locks_guard = threading.Lock()


def engine_lock(engine):

    with _locks_guard:
        return _engine_locks.setdefault(engine, threading.Lock())


def wait_for_turn(engine):

    elapsed = time.monotonic() - _engine_last_request.get(engine, 0)

    if elapsed < ENGINE_MIN_INTERVAL:
        time.sleep(ENGINE_MIN_INTERVAL - elapsed)

    _engine_last_request[engine] = time.monotonic()


# --------------------------------------------------
# RESULT NORMALISATION
# --------------------------------------------------

def absolute_url(url):
    """Engines sometimes return scheme-less URLs: //live.staticflickr.com/..."""

    if not url:
        return ""

    url = url.strip()

    if url.startswith("//"):
        return "https:" + url

    return url


def parse_resolution(text):
    """'734 x 404', '281×420' or a mis-decoded '2000�1125' -> (734, 404)."""

    numbers = re.findall(r"\d{2,5}", text or "")

    if len(numbers) >= 2:
        return int(numbers[0]), int(numbers[1])

    return None, None


def normalise_result(result):

    image_url = absolute_url(result.get("img_src"))
    thumbnail_url = absolute_url(result.get("thumbnail_src") or result.get("thumbnail"))

    width, height = parse_resolution(result.get("resolution"))

    return {
        "title": (result.get("title") or "").strip(),
        "page_url": absolute_url(result.get("url")),
        "image_url": image_url,
        "thumbnail_url": thumbnail_url or image_url,
        "width": width,
        "height": height
    }


# --------------------------------------------------
# REQUESTS
# --------------------------------------------------

def request_page(engine, query, page):
    """One SearXNG request. Returns (results, error_message)."""

    params = {
        "q": query,
        "engines": engine,
        "format": "json",
        "pageno": page,
        "safesearch": 0
    }

    with engine_lock(engine):

        wait_for_turn(engine)

        try:
            response = requests.get(SEARXNG_URL, params=params, timeout=SEARXNG_TIMEOUT)
        except requests.ConnectionError as error:
            raise SearxngUnavailable(f"SearXNG is not reachable at {SEARXNG_URL}") from error

    response.raise_for_status()

    data = response.json()

    error = None

    for name, message in data.get("unresponsive_engines", []):

        if name == engine:
            error = message

    return data.get("results", []), error


def search_engine(engine, query, count, paging=True):
    """
    Collect up to `count` images from one engine.

    Returns (items, exhausted, error). `exhausted` means the engine
    had nothing more to give, so a cached copy is complete even if
    it holds fewer than `count` images. Raises EngineBlocked when
    the engine refuses us before returning anything.
    """

    items = []
    seen = set()
    error = None
    exhausted = False

    for page in range(1, MAX_PAGES + 1):

        try:
            results, error = request_page(engine, query, page)
        except (requests.RequestException, ValueError) as exc:
            error = str(exc)
            break

        if error and BLOCKED_PATTERN.search(error) and not items:
            raise EngineBlocked(error)

        added = 0

        for result in results:

            item = normalise_result(result)

            key = item["image_url"] or item["page_url"]

            if not item["image_url"] or key in seen:
                continue

            seen.add(key)
            items.append(item)
            added += 1

        if added == 0 and not error:
            exhausted = True
            break

        if len(items) >= count or not paging or error:
            break

    if not paging:
        exhausted = True

    return items[:count], exhausted, error


# --------------------------------------------------
# INSTANCE INFORMATION
# --------------------------------------------------

_config_cache = {"at": 0, "engines": None, "error": None}


def instance_engines(max_age=300):
    """
    {engine_name: {"enabled": bool, "paging": bool}} from /config,
    or None when SearXNG cannot be reached (see unreachable_reason()).
    """

    if _config_cache["engines"] is not None and time.time() - _config_cache["at"] < max_age:
        return _config_cache["engines"]

    try:
        response = requests.get(urljoin(SEARXNG_URL, "/config"), timeout=5)
        response.raise_for_status()
        config = response.json()
    except (requests.RequestException, ValueError) as error:
        _config_cache["error"] = str(error)
        return None

    engines = {
        engine["name"]: {
            "enabled": engine.get("enabled", False),
            "paging": engine.get("paging", False)
        }
        for engine in config.get("engines", [])
    }

    _config_cache.update(at=time.time(), engines=engines, error=None)

    return engines


def unreachable_reason():
    """
    Why SearXNG can't be reached, in words an editor can act on: which
    address was tried, and what to check where the app is running.
    """

    local_address = "localhost" in SEARXNG_URL or "127.0.0.1" in SEARXNG_URL

    if HOSTED and local_address:
        return (
            f"SearXNG is not reachable: the app is looking for it at {SEARXNG_URL}, which only "
            "exists on a PC. In Railway, add the variable SEARXNG_URL = "
            "http://searxng.railway.internal:8080/search to the app service, then redeploy."
        )

    if HOSTED:
        return (
            f"SearXNG is not reachable at {SEARXNG_URL}. In Railway, check that the SearXNG "
            "service is named exactly 'searxng', shows Online, and was built from the "
            "/deploy/searxng root directory. Technical detail: "
            f"{(_config_cache.get('error') or 'no response')[:200]}"
        )

    return (
        f"SearXNG is not reachable at {SEARXNG_URL}. Start Docker Desktop (and the SearXNG "
        "container), then press Retry."
    )
