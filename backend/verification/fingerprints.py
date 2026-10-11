"""
Image fingerprints: perceptual hash + face embeddings per thumbnail.

Thumbnails are read into memory only - nothing is written to disk.
Fingerprints are stored centrally, so an image seen in one project
is never fetched again for another.
"""

import io
import json
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import requests
from PIL import Image, ImageFile

import db
from config import FINGERPRINT_WORKERS

from . import face


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0 Safari/537.36"
)

MAX_THUMBNAIL_BYTES = 4_000_000

# Enough of the start of a JPEG/PNG/WebP to read its dimensions.
SIZE_PROBE_BYTES = 65_536


def fetch_bytes(url, limit, timeout=12):

    response = requests.get(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "image/*,*/*;q=0.8"},
        timeout=timeout,
        stream=True
    )

    response.raise_for_status()

    data = bytearray()

    for chunk in response.iter_content(16_384):

        data.extend(chunk)

        if len(data) >= limit:
            break

    response.close()

    return bytes(data)


# --------------------------------------------------
# PERCEPTUAL HASH
# --------------------------------------------------

def dhash(image, size=8):
    """
    64-bit difference hash. Resized, re-compressed or lightly
    re-coloured copies of one photograph get (nearly) the same hash.
    """

    grey = image.convert("L").resize((size + 1, size), Image.LANCZOS)

    pixels = np.asarray(grey, dtype=np.int16)

    bits = (pixels[:, 1:] > pixels[:, :-1]).flatten()

    value = 0

    for bit in bits:
        value = (value << 1) | int(bit)

    return f"{value:016x}"


def hamming(hash_a, hash_b):

    if not hash_a or not hash_b:
        return 64

    return bin(int(hash_a, 16) ^ int(hash_b, 16)).count("1")


# --------------------------------------------------
# FINGERPRINTS
# --------------------------------------------------

def compute(thumb_url):

    try:

        data = fetch_bytes(thumb_url, MAX_THUMBNAIL_BYTES)

        image = Image.open(io.BytesIO(data))
        image.load()
        image = image.convert("RGB")

        embeddings, sizes = face.embed_faces(np.asarray(image)[:, :, ::-1].copy())

        return {
            "thumb_url": thumb_url,
            "dhash": dhash(image),
            "faces": face.to_blob(embeddings),
            "face_count": len(embeddings),
            "face_px": json.dumps(sizes),
            "thumb_w": image.width,
            "thumb_h": image.height,
            "error": None
        }

    except Exception as error:

        return {
            "thumb_url": thumb_url, "dhash": None, "faces": None,
            "face_count": None, "face_px": None, "thumb_w": None, "thumb_h": None,
            "error": str(error)[:200]
        }


def load(thumb_urls):
    """{thumb_url: fingerprint row} for URLs already fingerprinted."""

    found = {}

    urls = list(thumb_urls)

    for start in range(0, len(urls), 500):

        chunk = urls[start:start + 500]

        marks = ",".join("?" for _ in chunk)

        for row in db.query(f"SELECT * FROM fingerprints WHERE thumb_url IN ({marks})", chunk):
            found[row["thumb_url"]] = dict(row)

    return found


def ensure(thumb_urls, progress=None, faces_needed=True, should_stop=None):
    """
    Fingerprint every URL that has no stored fingerprint yet (or was
    fingerprinted before the face models were installed). `should_stop`
    is asked after each image; when it says yes, the rest are skipped.
    """

    urls = {url for url in thumb_urls if url}

    known = load(urls)

    # Also redo images fingerprinted before the face models (or face
    # sizes) existed.
    missing = [
        url for url in urls
        if url not in known
        or (faces_needed and face.available() and not known[url]["error"]
            and (known[url]["face_count"] is None or known[url].get("face_px") is None))
    ]

    done = 0

    executor = ThreadPoolExecutor(max_workers=FINGERPRINT_WORKERS)

    try:

        for row in executor.map(compute, missing):

            db.execute(
                """
                INSERT OR REPLACE INTO fingerprints
                    (thumb_url, dhash, faces, face_count, face_px, thumb_w, thumb_h, error, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row["thumb_url"], row["dhash"], row["faces"], row["face_count"], row["face_px"],
                 row["thumb_w"], row["thumb_h"], row["error"], db.now())
            )

            known[row["thumb_url"]] = row

            done += 1

            if progress:
                progress(done, len(missing))

            if should_stop and should_stop():
                break

    finally:
        # Images not started yet are dropped; the few in flight finish.
        executor.shutdown(wait=True, cancel_futures=True)

    return known


# --------------------------------------------------
# ORIGINAL IMAGE DIMENSIONS
# --------------------------------------------------

def probe_size(image_url):
    """(width, height) read from the first bytes of the image, or (None, None)."""

    try:

        data = fetch_bytes(image_url, SIZE_PROBE_BYTES, timeout=8)

        parser = ImageFile.Parser()
        parser.feed(data)

        if parser.image:
            return parser.image.size

    except Exception:
        pass

    return None, None


def ensure_sizes(image_urls, should_stop=None):
    """{image_url: (width, height)} for images whose size the engine did not report."""

    urls = [url for url in set(image_urls) if url]

    sizes = {}

    for start in range(0, len(urls), 500):

        chunk = urls[start:start + 500]
        marks = ",".join("?" for _ in chunk)

        for row in db.query(f"SELECT * FROM image_sizes WHERE image_url IN ({marks})", chunk):
            sizes[row["image_url"]] = (row["width"], row["height"])

    missing = [url for url in urls if url not in sizes]

    executor = ThreadPoolExecutor(max_workers=FINGERPRINT_WORKERS)

    try:

        for url, (width, height) in zip(missing, executor.map(probe_size, missing)):

            sizes[url] = (width, height)

            db.execute(
                "INSERT OR REPLACE INTO image_sizes (image_url, width, height, fetched_at) VALUES (?, ?, ?, ?)",
                (url, width, height, db.now())
            )

            if should_stop and should_stop():
                break

    finally:
        executor.shutdown(wait=True, cancel_futures=True)

    return sizes
