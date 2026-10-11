"""
Identity cross-check: is this actually the person we searched for?

Two signals:

1. Metadata - does the title / page URL name the actor, the role,
   the show? Cheap, always available, never used to remove anything.

2. Faces - a reference identity is built from the actor's own most
   reliable results (single-face images whose captions name them),
   separately for the "then" and "now" eras because faces change a
   lot over 30 years. Every candidate's faces are compared with it.

Only a confident face mismatch removes an image (status "rejected",
hidden but still viewable). No face, a blurry face or no reference
means the image stays - the editor decides.
"""

import re
import unicodedata

import numpy as np

from search.sources import get_source_site

from . import face


# Sites whose captions are reliably about the right person.
TRUSTED_SITES = {"IMDb", "Fandom", "Wikipedia", "Wikimedia"}

# Photos from the production era, judged against the young face.
THEN_CATEGORIES = {"then", "character", "scene", "tn_then"}

# Manual searches have no era; they share the "now" reference so a
# single typed query can still learn and check the face.
NOW_CATEGORIES = {"current", "later_life", "manual", "tn_now"}

# Faces this similar belong to one identity cluster.
CLUSTER_SIMILARITY = 0.45
MIN_CLUSTER = 3
MAX_REFERENCE = 40

# With only the other era's reference, demand a stronger mismatch
# before removing (ageing lowers similarity).
CROSS_ERA_DIFFERENT = 0.12

# Group shots: a missed small face must not remove the image.
MAX_FACES_TO_REJECT = 3

# Topics where other people are expected in the frame (a spouse, a
# child, a co-star); a multi-person photo there is never removed.
COMPANION_CATEGORIES = {"relationship", "family", "event", "career", "scene", "manual"}

# Best evidence wins when duplicates of one photograph disagree.
STATUS_RANK = {"verified": 0, "uncertain": 1, "name_match": 2, "unverified": 3, "rejected": 4}


# --------------------------------------------------
# METADATA
# --------------------------------------------------

def normalize_text(text):
    """Lower-case, strip accents and punctuation."""

    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    # Underscores separate words in file names: "0_Caroline-Catz.jpg".
    text = re.sub(r"[^\w\s]|_", " ", text.casefold())

    return re.sub(r"\s+", " ", text).strip()


def contains_phrase(text, phrase):

    phrase = normalize_text(phrase)

    return bool(phrase) and f" {phrase} " in f" {text} "


def score_metadata(result, actor, role="", show=""):
    """
    How strongly the caption and page URL point at the right person.
    Returns (score, reasons).
    """

    text = normalize_text(" ".join([
        result.get("title") or "",
        (result.get("page_url") or "").replace("-", " ").replace("_", " ")
    ]))

    score = 0
    reasons = []

    surname = actor.split()[-1] if actor else ""

    if actor and contains_phrase(text, actor):
        score += 5
        reasons.append("name in caption")
    elif surname and len(surname) > 2 and contains_phrase(text, surname):
        score += 2
        reasons.append("surname in caption")

    if role and contains_phrase(text, role):
        score += 4
        reasons.append("character in caption")

    if show and contains_phrase(text, show):
        score += 2
        reasons.append("show in caption")

    if get_source_site(result.get("page_url")) in TRUSTED_SITES:
        score += 1
        reasons.append("trusted site")

    return score, reasons


# --------------------------------------------------
# REFERENCE IDENTITY
# --------------------------------------------------

def dominant_cluster(embeddings):
    """
    The largest group of mutually similar faces - across many results
    for one actor, that is the actor. None if no clear group exists.
    """

    if len(embeddings) < MIN_CLUSTER:
        return None

    matrix = np.vstack(embeddings)

    similarity = matrix @ matrix.T

    neighbours = similarity >= CLUSTER_SIMILARITY

    centre = int(np.argmax(neighbours.sum(axis=1)))

    members = matrix[neighbours[centre]]

    if len(members) < MIN_CLUSTER:
        return None

    # Tie-break away from a co-star: the cluster must be a real share of the pool.
    if len(members) < 0.2 * len(matrix):
        return None

    return members[:MAX_REFERENCE]


def build_references(candidates):
    """
    candidates: dicts with "category", "meta_score", "faces" (N x 128).
    Returns {"then": array | None, "now": array | None}.
    """

    pools = {"then": [], "now": []}

    for candidate in candidates:

        faces = candidate["faces"]

        # Only clear, unambiguous portraits whose caption names the person.
        if len(faces) != 1 or candidate["meta_score"] < 4:
            continue

        if (candidate.get("face_px") or [0])[0] < face.MIN_FACE_TO_REJECT:
            continue

        if candidate["category"] in THEN_CATEGORIES:
            pools["then"].append(faces[0])
        elif candidate["category"] in NOW_CATEGORIES:
            pools["now"].append(faces[0])

    return {era: dominant_cluster(pool) for era, pool in pools.items()}


# --------------------------------------------------
# DECISION
# --------------------------------------------------

def decide(candidate, references):
    """
    Returns (status, similarity, note):
      verified   - a face matches the reference identity
      rejected   - faces are clearly someone else (hidden)
      uncertain  - a face was found but the match is inconclusive
      name_match - no usable face; the caption names the person
      unverified - no usable face and no caption match
    """

    faces = candidate["faces"]

    fallback = "name_match" if candidate["meta_score"] >= 4 else "unverified"

    if faces is None or len(faces) == 0:
        return fallback, None, "no face to compare"

    own_era = "then" if candidate["category"] in THEN_CATEGORIES else "now"
    other_era = "now" if own_era == "then" else "then"

    parts = [r for r in (references.get(own_era), references.get(other_era)) if r is not None]

    if not parts:
        return fallback, None, "not enough reliable photos to learn this face"

    reference = np.vstack(parts)

    similarity = face.best_similarity(faces, reference)

    if similarity >= face.MATCH:
        return "verified", similarity, "face matches"

    sizes = candidate.get("face_px") or []

    if not any(size >= face.MIN_FACE_TO_REJECT for size in sizes):
        return "uncertain", similarity, "faces too small to judge"

    if candidate["category"] in COMPANION_CATEGORIES:

        if len(faces) > 1:
            return "uncertain", similarity, "other people in the photo; person not confirmed"

        # A couple shot where only the partner's face is visible to the
        # detector: trust a caption that names the actor.
        if candidate["meta_score"] >= 5:
            return "uncertain", similarity, "caption names the person; their face was not found"

    reject_below = (
        face.DIFFERENT if references.get(own_era) is not None else CROSS_ERA_DIFFERENT
    )

    if similarity < reject_below and len(faces) <= MAX_FACES_TO_REJECT:
        return "rejected", similarity, "face belongs to someone else"

    return "uncertain", similarity, "face match inconclusive"
