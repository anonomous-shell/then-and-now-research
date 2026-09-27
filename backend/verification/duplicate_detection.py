"""
Duplicate detection: the same photograph found on several sites or by
several queries is shown once, with every place it was found kept.

Two results are the same photograph when their image URLs normalise to
the same key (sizes / variants of one file) or their thumbnails have
nearly the same perceptual hash (re-uploads, re-compressions).
"""

import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .fingerprints import hamming


# Query parameters that only change size / format / tracking,
# never which picture is served.
RESIZE_PARAMS = {
    "w", "h", "width", "height", "resize", "fit", "crop", "quality",
    "auto", "format", "fm", "dpr", "size", "scale", "strip", "ssl"
}

# dHash bits that may differ between copies of one photograph.
MAX_HASH_DISTANCE = 6


# --------------------------------------------------
# URL NORMALISATION
# --------------------------------------------------

def normalize_url(url):
    """
    Reduce an image URL to a key that is the same for
    every size / variant of the same picture.
    """

    if not url:
        return ""

    try:
        parts = urlparse(url.strip())
    except ValueError:
        return url.strip().lower()

    host = parts.netloc.lower()

    if host.startswith("www."):
        host = host[4:]

    path = parts.path.rstrip("/")

    # WordPress thumbnails: photo-300x200.jpg -> photo.jpg
    path = re.sub(r"-\d{2,5}x\d{2,5}(?=\.\w+$)", "", path)

    # Amazon / IMDb: ..._V1_UX300_CR0,0,300,450_AL_.jpg -> ..._V1_.jpg
    path = re.sub(r"\._V1_[^/]*?(?=\.\w+$)", "._V1_", path)

    # Pinterest: /236x/.. /474x/.. /736x/.. /originals/.. are one pin.
    if host.endswith("pinimg.com"):
        path = re.sub(r"^/(?:\d+x\d*|originals)/", "/", path)

    # Flickr size suffixes: 1234_abcd_c.jpg / 1234_abcd_n.jpg
    if host.endswith("staticflickr.com"):
        path = re.sub(r"_[a-z]\.(jpg|png)$", r".\1", path)

    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in RESIZE_PARAMS
        and not key.lower().startswith("utm_")
    ]

    return urlunparse(("", host, path.lower(), "", urlencode(sorted(query)), ""))


# --------------------------------------------------
# GROUPING
# --------------------------------------------------

def group_duplicates(items):
    """
    items: dicts with "id", "image_url", "dhash".
    Returns {id: group_key}; items showing the same photograph share
    a group key (the id of the group's first item).
    """

    parent = {item["id"]: item["id"] for item in items}

    def find(node):

        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]

        return node

    def union(a, b):

        root_a, root_b = find(a), find(b)

        if root_a != root_b:
            # Keep the earliest item as the root.
            if root_a < root_b:
                parent[root_b] = root_a
            else:
                parent[root_a] = root_b

    by_url = {}

    for item in items:

        key = normalize_url(item.get("image_url"))

        if key:
            if key in by_url:
                union(by_url[key], item["id"])
            else:
                by_url[key] = item["id"]

    # Near-blank images (placeholders, solid backgrounds) all hash alike.
    hashed = [
        item for item in items
        if item.get("dhash") and 6 <= bin(int(item["dhash"], 16)).count("1") <= 58
    ]

    # Pairwise is fine: one intent holds at most a few hundred images.
    for index, first in enumerate(hashed):

        for second in hashed[index + 1:]:

            if hamming(first["dhash"], second["dhash"]) <= MAX_HASH_DISTANCE:
                union(first["id"], second["id"])

    return {item["id"]: str(find(item["id"])) for item in items}
