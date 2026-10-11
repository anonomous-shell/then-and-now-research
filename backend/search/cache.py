"""
Search result cache, shared by every editor.

If "John Stamos 2026" was searched on Google Images yesterday, the
next request for it reuses those results instead of searching again,
unless the editor explicitly asks for a fresh search.
"""

from datetime import datetime, timedelta, timezone

import db


def cache_key(source, adapted_query, namespace=""):
    """
    Site-scoped sources share an engine but not results. A namespace
    keeps a research mode's searches apart (Then & Now Research uses
    "then_now"); Detailed Research has none, so its keys never change.
    """

    key = f"{source.engine}|{','.join(source.sites)}|{adapted_query.casefold()}"

    return f"{namespace}#{key}" if namespace else key


def get_cached(source, adapted_query, count, max_age_days, namespace=""):
    """
    Cached items for this search, or None when the cache is missing,
    too old, or holds fewer images than requested.
    """

    row = db.query_one(
        "SELECT items_json, exhausted, fetched_at FROM search_cache WHERE cache_key = ?",
        (cache_key(source, adapted_query, namespace),)
    )

    if not row:
        return None

    fetched_at = datetime.fromisoformat(row["fetched_at"])

    if datetime.now(timezone.utc) - fetched_at > timedelta(days=max_age_days):
        return None

    items = db.loads(row["items_json"], [])

    if len(items) < count and not row["exhausted"]:
        return None

    return items[:count]


def store(source, adapted_query, items, exhausted, namespace=""):

    db.execute(
        """
        INSERT INTO search_cache (cache_key, source_id, query, items_json, exhausted, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(cache_key) DO UPDATE SET
            items_json = excluded.items_json,
            exhausted = excluded.exhausted,
            fetched_at = excluded.fetched_at
        """,
        (
            cache_key(source, adapted_query, namespace),
            source.id,
            adapted_query,
            db.dumps(items),
            int(exhausted),
            db.now()
        )
    )
