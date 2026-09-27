"""
Search source modules.

Each source is an independent module with its own access method and
its own query adaptation. All of them currently go through SearXNG,
but a source backed by a paid API or another method only has to
implement the same `search()` / `adapt()` interface. A failing source
never stops the others.
"""

import os
from urllib.parse import urlparse

from .searxng_client import instance_engines, search_engine


NEWS_SITES = [
    site.strip()
    for site in os.getenv(
        "NEWS_SITES",
        "dailymail.co.uk,people.com,hellomagazine.com,mirror.co.uk,express.co.uk,"
        "usmagazine.com,etonline.com,hollywoodreporter.com,variety.com,theguardian.com"
    ).split(",")
    if site.strip()
]


def domain_of(url):

    try:
        host = urlparse(url or "").netloc.lower().split(":")[0]
    except ValueError:
        return ""

    return host[4:] if host.startswith("www.") else host


def on_site(url, sites):

    host = domain_of(url)

    return any(host == site or host.endswith("." + site) for site in sites)


# --------------------------------------------------
# SOURCE MODULE
# --------------------------------------------------

class SearxngSource:
    """
    An image source reached through one SearXNG engine.

    engine      -- SearXNG engine name
    exclusions  -- engine honours -"term" exclusions
    operators   -- engine understands quotes / operators at all
    sites       -- restrict to these domains with site: (via Google Images)
    """

    def __init__(self, id, name, engine, exclusions=False, operators=True,
                 sites=None, paging=True, note=""):

        self.id = id
        self.name = name
        self.engine = engine
        self.exclusions = exclusions
        self.operators = operators
        self.sites = sites or []
        self.paging = paging
        self.note = note

    # ---------- query adaptation ----------

    def adapt(self, query, exclusions=()):
        """
        Turn the generic query into the string this source should
        receive. The research intent stays the same; only the
        phrasing changes per source.
        """

        query = query.strip()

        if not self.operators:
            return query.replace('"', "")

        if self.sites:

            if len(self.sites) == 1:
                return f"{query} site:{self.sites[0]}"

            scope = " OR ".join(f"site:{site}" for site in self.sites)

            return f"{query} ({scope})"

        if self.exclusions and exclusions:
            return query + "".join(f' -"{term}"' for term in exclusions)

        return query

    # ---------- searching ----------

    def search(self, adapted_query, count):
        """Returns (items, exhausted, error); may raise EngineBlocked."""

        items, exhausted, error = search_engine(
            self.engine,
            adapted_query,
            count if not self.sites else count * 2,
            paging=self.paging
        )

        # site: is a hint to the engine, not a guarantee.
        if self.sites:
            items = [i for i in items if on_site(i["page_url"], self.sites)][:count]

        return items, exhausted, error

    def status(self):
        """'ok', 'disabled' (engine off in SearXNG) or 'offline'."""

        engines = instance_engines()

        if engines is None:
            return "offline"

        engine = engines.get(self.engine)

        if not engine or not engine["enabled"]:
            return "disabled"

        return "ok"

    def to_dict(self):
        return {"id": self.id, "name": self.name, "note": self.note}


# --------------------------------------------------
# REGISTRY
# --------------------------------------------------

SOURCES = [
    SearxngSource("google", "Google Images", "google images", exclusions=True),
    SearxngSource("bing", "Bing Images", "bing images", exclusions=True),
    SearxngSource("pinterest", "Pinterest", "pinterest", operators=False),
    SearxngSource("yandex", "Yandex Images", "yandex images"),
    SearxngSource("duckduckgo", "DuckDuckGo Images", "duckduckgo images", exclusions=True),
    SearxngSource(
        "reddit", "Reddit", "google images", sites=["reddit.com"],
        note="Reddit pages found through Google Images"
    ),
    SearxngSource(
        "imdb", "IMDb", "google images", sites=["imdb.com"],
        note="IMDb pages found through Google Images"
    ),
    SearxngSource(
        "news", "News websites", "google images", sites=NEWS_SITES,
        note="Entertainment news sites found through Google Images"
    ),
    SearxngSource("brave", "Brave Images", "brave.images", exclusions=True, paging=False),
    SearxngSource(
        "instagram", "Instagram", "google images", sites=["instagram.com"],
        note="Public Instagram pages indexed by Google"
    ),
    SearxngSource(
        "facebook", "Facebook", "google images", sites=["facebook.com"],
        note="Public Facebook pages indexed by Google"
    ),
    SearxngSource(
        "x", "X / Twitter", "google images", sites=["x.com", "twitter.com"],
        note="Public X posts indexed by Google"
    ),
    SearxngSource("flickr", "Flickr", "flickr", operators=False),
    SearxngSource("wikimedia", "Wikimedia Commons", "wikicommons.images", operators=False),
    SearxngSource(
        "qwant", "Qwant Images", "qwant images",
        note="Often answers with a CAPTCHA"
    )
]

SOURCES_BY_ID = {source.id: source for source in SOURCES}

# Order and selection a brand-new editor starts with.
DEFAULT_SOURCE_ORDER = ["google", "bing", "pinterest", "yandex", "duckduckgo", "reddit"]


def get_source(source_id):
    return SOURCES_BY_ID.get(source_id)


def default_source_settings():
    """[{id, enabled}] in priority order, every known source included."""

    ordered = DEFAULT_SOURCE_ORDER + [
        source.id for source in SOURCES if source.id not in DEFAULT_SOURCE_ORDER
    ]

    return [
        {"id": source_id, "enabled": source_id in DEFAULT_SOURCE_ORDER}
        for source_id in ordered
    ]


def normalise_source_settings(settings):
    """
    Keep saved settings valid when sources are added or removed:
    unknown ids are dropped, new sources are appended disabled.
    """

    result = []
    seen = set()

    for entry in settings or []:

        source_id = entry.get("id")

        if source_id in SOURCES_BY_ID and source_id not in seen:
            seen.add(source_id)
            result.append({"id": source_id, "enabled": bool(entry.get("enabled"))})

    for source in SOURCES:

        if source.id not in seen:
            result.append({"id": source.id, "enabled": False})

    return result


def enabled_sources(settings):
    """Source modules to search, in the user's priority order."""

    return [
        SOURCES_BY_ID[entry["id"]]
        for entry in normalise_source_settings(settings)
        if entry["enabled"]
    ]


# --------------------------------------------------
# DISPLAY NAMES FOR PAGE DOMAINS
# --------------------------------------------------

SITE_NAMES = {
    "reddit.com": "Reddit",
    "instagram.com": "Instagram",
    "pinterest.com": "Pinterest",
    "facebook.com": "Facebook",
    "fandom.com": "Fandom",
    "imdb.com": "IMDb",
    "x.com": "X",
    "twitter.com": "X",
    "wikipedia.org": "Wikipedia",
    "wikimedia.org": "Wikimedia",
    "youtube.com": "YouTube",
    "flickr.com": "Flickr",
    "gettyimages.com": "Getty Images",
    "shutterstock.com": "Shutterstock",
    "alamy.com": "Alamy"
}


def get_source_site(url):
    """
    The website a page belongs to, e.g. "harrypotter.fandom.com" -> "Fandom".
    Unknown domains are returned as-is ("dailymail.co.uk").
    """

    domain = domain_of(url)

    if not domain:
        return "Unknown"

    for known, name in SITE_NAMES.items():

        if domain == known or domain.endswith("." + known):
            return name

    # Pinterest has a country subdomain per market: uk.pinterest.com
    if ".pinterest." in "." + domain:
        return "Pinterest"

    return domain
