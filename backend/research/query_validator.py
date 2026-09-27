"""
Query validation before anything is sent to a search engine.

For every generated query we ask:

  1. Is the correct person included?
  2. Is the intended subject included?
  3. Is this the correct visual category (no terms from another era)?
  4. Is the query unnecessarily long?
  5. Is the query too broad?
  6. Does it accidentally ask for a "Then & Now" comparison?
  7. Does it contain storytelling language?
  8. Are the named entities preserved intact?
  9. Could it reasonably produce the image we want (no generic
     placeholders such as "controversy")?

A failed query is dropped and the generator tries the next template.
"""

import re
import unicodedata


MAX_CONTENT_WORDS = 9

MAX_CHARS = 110

MAX_ENTITY_WORDS = 6

THEN_AND_NOW = re.compile(
    r"\bthen\s*(?:&|and|n)\s*now\b|\bnow\s*(?:&|and)\s*then\b|\bthen\s*/\s*now\b",
    flags=re.IGNORECASE
)

BEFORE_AFTER = re.compile(r"\bbefore\s*(?:and\s*)?after\b", flags=re.IGNORECASE)

# Words that turn an entity into a narrative fragment.
STORY_WORDS = {
    "was", "were", "is", "are", "when", "who", "which", "that", "had", "has", "have",
    "would", "could", "should", "because", "while", "became", "since", "she", "he",
    "they", "her", "his", "their", "him", "did", "didn't", "not", "never", "very",
    "really", "just", "then", "later", "until", "after", "before", "whom", "whose"
}

# Category words that must be replaced by the actual subject.
GENERIC_SUBJECTS = {
    "controversy", "scandal", "drama", "incident", "issue", "problem", "event",
    "career", "personal life", "life", "news", "story", "health", "relationship"
}

# Entity slots whose values come from the script.
ENTITY_SLOTS = {
    "character", "show", "partner", "family_member", "project", "role", "costar",
    "topic", "change", "event", "outlet", "scene_detail", "location", "detail",
    "relation_word", "family_relation"
}


def fold(text):
    """Lower-case, strip accents and punctuation, for comparisons only."""

    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^\w\s&]", " ", text.casefold())

    return re.sub(r"\s+", " ", text).strip()


def contains(query, term):
    return f" {fold(term)} " in f" {fold(query)} " if fold(term) else False


def query_key(query):
    """Order-insensitive identity: "A B" and "B A" are the same search."""

    return " ".join(sorted(fold(query).split()))


def check_entity(value):
    """Reasons an entity value is unusable (narrative, truncated...)."""

    reasons = []

    words = fold(value).split()

    if len(words) > MAX_ENTITY_WORDS:
        reasons.append(f"entity too long: “{value}”")

    if set(words) & STORY_WORDS:
        reasons.append(f"storytelling language in “{value}”")

    if words and words[-1] in {"and", "of", "the", "with", "a", "an", "to", "in"}:
        reasons.append(f"entity looks truncated: “{value}”")

    if str(value).count("(") != str(value).count(")") or str(value).count('"') % 2:
        reasons.append(f"unbalanced punctuation in “{value}”")

    return reasons


def validate(query, intent, used_slots, without_actor=False):
    """Return a list of reasons the query fails; empty means valid."""

    params = intent["params"]
    kind = intent["kind"]
    actor = params.get("actor", "")

    reasons = []

    if not fold(query):
        return ["empty query"]

    # 1. the person
    if not without_actor and actor and not contains(query, actor):
        reasons.append("missing the person's name")

    if without_actor and not any(
        contains(query, params.get(slot)) for slot in ("character", "show") if params.get(slot)
    ):
        reasons.append("no person, character or production named")

    # 2. the intended subject
    subjects = intent.get("subject_terms") or []

    if subjects and not any(contains(query, term) for term in subjects):
        reasons.append("intended subject missing")

    # 3. the visual category
    for term in intent.get("conflict_terms") or []:
        if contains(query, term):
            reasons.append(f"“{term}” belongs to a different visual category")

    # 4. length
    content_words = fold(query).split()

    if len(content_words) > MAX_CONTENT_WORDS or len(query) > MAX_CHARS:
        reasons.append("query too long")

    # 5. breadth
    if actor and fold(query) == fold(actor):
        reasons.append("too broad: name only")

    if len(content_words) < 2:
        reasons.append("too broad")

    # 6. "Then & Now" comparisons
    if THEN_AND_NOW.search(query):
        reasons.append("asks for a Then & Now comparison graphic")

    if BEFORE_AFTER.search(query) and kind != "transformation":
        reasons.append("asks for a before/after comparison")

    # 7 + 8. entities: no narrative, nothing truncated
    for slot in used_slots:
        if slot in ENTITY_SLOTS:
            reasons.extend(check_entity(params.get(slot)))

    # 9. generic placeholders instead of the actual subject
    for slot in used_slots:
        if slot in ENTITY_SLOTS and fold(params.get(slot)) in GENERIC_SUBJECTS:
            reasons.append(f"generic “{params.get(slot)}” instead of the actual subject")

    return list(dict.fromkeys(reasons))
