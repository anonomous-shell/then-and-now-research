"""
Query intelligence: search intent -> several short validated queries.

    generate -> validate -> good? -> keep
                           '-> no  -> try the next template

Each intent gets several slightly different queries (multi-query),
because each wording surfaces different photographs.
"""

import re
import string

from .query_templates import WITHOUT_ACTOR, templates_for
from .query_validator import query_key, validate


# Extra variations for the two standard categories the videos rely on.
QUOTA_BONUS = {"character": 1, "current": 2}

# Learned template statistics only count once enough editor feedback exists.
MIN_FEEDBACK = 10


def slot_names(pattern):
    return [name for _, name, _, _ in string.Formatter().parse(pattern) if name]


def fill(pattern, params):
    """Fill a template, or None when a slot has no value."""

    names = slot_names(pattern)

    values = {}

    for name in names:

        value = params.get(name)

        if value in (None, ""):
            return None, names

        values[name] = str(value).strip()

    query = pattern.format(**values)

    return re.sub(r"\s+", " ", query).strip(), names


def order_templates(templates, template_stats):
    """
    Move templates that editors found useful up, and ones that
    mostly produced unusable results down. Library order is kept
    until a template has enough feedback to judge.
    """

    def weight(entry):

        position, (template_id, _) = entry

        stats = (template_stats or {}).get(template_id)

        if not stats or stats["rated"] < MIN_FEEDBACK:
            return position

        # Useful rate 0..1 shifts a template up to 3 places either way.
        return position - (stats["useful_rate"] - 0.5) * 6

    return [template for _, template in sorted(enumerate(templates), key=weight)]


def quota_for(intent, queries_per_intent):

    if intent["kind"] == "manual":
        return 1

    if intent["kind"] == "era":
        return max(1, queries_per_intent - 1)

    return queries_per_intent + QUOTA_BONUS.get(intent["kind"], 0)


def generate_queries(intent, queries_per_intent=3, seen_keys=None, template_stats=None):
    """
    Returns (accepted, rejected); each entry is
    {"text", "template_id", "reasons"}. `seen_keys` de-duplicates
    across all intents of one cast member.
    """

    seen_keys = set() if seen_keys is None else seen_keys

    quota = quota_for(intent, queries_per_intent)

    accepted = []
    rejected = []

    templates = order_templates(templates_for(intent["kind"]), template_stats)

    for template_id, pattern in templates:

        if len(accepted) >= quota:
            break

        text, used_slots = fill(pattern, intent["params"])

        if text is None:
            continue

        if intent["kind"] == "manual":
            reasons = [] if text.strip() else ["empty query"]
        else:
            reasons = validate(text, intent, used_slots, template_id in WITHOUT_ACTOR)

        key = query_key(text)

        if not reasons and key in seen_keys:
            reasons = ["duplicate of another query for this person"]

        entry = {"text": text, "template_id": template_id, "reasons": reasons}

        if reasons:
            rejected.append(entry)
            continue

        seen_keys.add(key)
        accepted.append(entry)

    return accepted, rejected
