"""
Visual intent engine: facts -> search intents.

A search intent is the permanent research requirement ("find Caroline
Catz and Michael Higgs together"). Queries are generated from it
later and can change without changing what we are looking for.

Every cast member gets the standard intents (character / then, the
actor during the show, current / now); everything else comes only
from what the script actually discusses.
"""

import re
from datetime import date

from .query_templates import CATEGORIES


# Character labels that mean the person appears as themselves.
SELF_ROLES = {"self", "himself", "herself", "host", "narrator", "themselves"}

# Keep the research focused: at most this many intents per category.
CATEGORY_LIMITS = {
    "career": 4, "relationship": 3, "family": 3, "transformation": 3,
    "event": 3, "controversy": 3, "interview": 2, "scene": 2,
    "location": 2, "detail": 3
}

# Terms that satisfy "the intended subject is in the query".
SUBJECT_SLOTS = {
    "character": ["character", "show"],
    "era": ["show_year", "show"],
    "current": ["year", "year_1", "year_2", "recent", "latest", "interview", "red carpet", "appearance"],
    "later_life": ["final_year", "later", "final", "last"],
    "career": ["project", "topic", "costar"],
    "relationship": ["partner", "relation_word"],
    "family": ["family_member", "family_relation", "family", "children"],
    "transformation": ["change", "visual_change", "transformation"],
    "event": ["event"],
    "controversy": ["event"],
    "interview": ["outlet", "interview"],
    "scene": ["scene_detail", "scene"],
    "location": ["location"],
    "detail": ["detail"],
    "manual": []
}

# Terms that would pull the wrong era into a query.
CONFLICTING_SLOTS = {
    "current": ["show", "character"],
    "character": ["year", "year_1", "year_2", "recent", "latest"],
    "era": ["year", "year_1", "year_2", "recent", "latest"]
}


# --------------------------------------------------
# HELPERS
# --------------------------------------------------

def playable_character(character):
    """
    Return the character name, or "" when the actor plays
    themselves ("Self", "Self, Host", "Self / Sparkle Farkel").
    """

    parts = [
        part.strip()
        for part in re.split(r"[/,]", character or "")
        if part.strip()
    ]

    roles = [p for p in parts if p.lower() not in SELF_ROLES]

    return roles[0] if roles else ""


def actor_died(actor, entities):
    """
    Decide whether the section says the *actor* died, as opposed
    to a parent or spouse ("until his death in 2007").
    """

    surname = (actor or "").split()[-1].lower() if actor else ""

    for event in entities["events"]:

        if event["type"] != "death":
            continue

        sentence = event["sentence"].lower()

        if re.search(r"\b(?:killed (?:him|her)|(?:he|she) died|died .*\baged? \d+)", sentence):
            return event

        if surname and re.search(rf"\b{re.escape(surname)}\b.*\b(?:died|passed away)\b", sentence):
            return event

    return None


def resolve_terms(names, params):
    """Slot names -> their values; plain words are kept as literal terms."""

    terms = []

    for name in names:

        if name in params:
            value = params.get(name)
            if value not in (None, ""):
                terms.append(str(value))
        elif " " in name or name.isalpha():
            terms.append(name)

    return terms


def goal_for(kind, actor, params):

    p = params

    if kind == "character":
        return f"{actor} in character as {p.get('character') or 'their role'} in {p.get('show') or 'the production'}"

    if kind == "era":
        when = f" ({p['show_year']})" if p.get("show_year") else ""
        return f"{actor} as they looked during {p.get('show') or 'the production'}{when}"

    if kind == "current":
        return f"Real recent photographs of {actor} ({p['year']}, falling back to {p['year_1']} / {p['year_2']})"

    if kind == "later_life":
        return f"Photographs of {actor} from their final years"

    if kind == "relationship":
        who = p.get("partner") or f"their {p.get('relation_word') or 'partner'}"
        return f"Photographs of {actor} together with {who}"

    if kind == "family":
        if p.get("family_member"):
            return f"{actor} with {p.get('family_relation', '')} {p['family_member']}".replace("  ", " ")
        return f"{actor} with their family ({p.get('family_relation') or 'family'})"

    if kind == "career":
        if p.get("project"):
            return f"{actor} in or promoting {p['project']}"
        if p.get("costar"):
            return f"{actor} together with co-star {p['costar']}"
        return f"{actor} connected to their {p.get('topic')}"

    if kind == "transformation":
        return f"Photographs showing {actor}'s {p.get('change')}"

    if kind in {"event", "controversy"}:
        return f"Photographs of {actor} connected to the {p.get('event')}"

    if kind == "interview":
        return f"{actor} interview photographs" + (f" ({p['outlet']})" if p.get("outlet") else "")

    if kind == "scene":
        detail = p.get("scene_detail")
        return f"Stills of the {detail + ' ' if detail else ''}scene with {p.get('character') or actor} in {p.get('show')}"

    if kind == "location":
        return f"{actor} at {p.get('location')}"

    if kind == "detail":
        return f"Imagery of {actor} related to {p.get('detail')}"

    return p.get("query", "")


def label_for(kind, actor, params):

    p = params

    labels = {
        "character": f"{actor} as {p.get('character')}" if p.get("character") else f"{actor} on {p.get('show') or 'screen'}",
        "era": f"During {p.get('show') or 'the show'}" + (f" ({p['show_year']})" if p.get("show_year") else ""),
        "current": f"{actor} today",
        "later_life": f"{actor} in later life",
        "relationship": f"With {p.get('partner') or p.get('relation_word') or 'partner'}",
        "family": f"Family: {p.get('family_member') or p.get('family_relation') or 'family'}",
        "career": p.get("project") or (f"With {p['costar']}" if p.get("costar") else p.get("topic", "")),
        "transformation": p.get("change", ""),
        "event": p.get("event", ""),
        "controversy": p.get("event", ""),
        "interview": f"Interview{': ' + p['outlet'] if p.get('outlet') else ''}",
        "scene": f"Scene: {p.get('scene_detail') or p.get('show') or ''}",
        "location": p.get("location", ""),
        "detail": p.get("detail", ""),
        "manual": p.get("query", "")
    }

    return labels.get(kind, kind)


def make_intent(kind, actor, params, evidence="", priority=5):

    # The actor during the show is the "Then" purpose; in character is
    # "Character / Role". Both are searched, but as separate requirements.
    category = "then" if kind == "era" else kind

    subjects = resolve_terms(SUBJECT_SLOTS.get(kind, []), params)

    # A recent show's year can equal a "now" year; that is not a conflict.
    conflicts = [
        term for term in resolve_terms(CONFLICTING_SLOTS.get(kind, []), params)
        if str(term).casefold() not in {str(s).casefold() for s in subjects}
    ]

    return {
        "kind": kind,
        "category": category,
        "label": label_for(kind, actor, params),
        "goal": goal_for(kind, actor, params),
        "evidence": evidence,
        "params": params,
        "subject_terms": subjects,
        "conflict_terms": conflicts,
        "priority": priority
    }


# --------------------------------------------------
# MAIN ENTRY POINT
# --------------------------------------------------

def build_intents(actor, character, show, analysis, show_years=None, reference_year=None):
    """
    Turn one cast member's analysis (fact_extractor / llm_analyzer
    output) into an ordered list of search intents.
    """

    reference_year = reference_year or date.today().year

    role = playable_character(character)

    show_years = sorted(show_years or [])

    base = {
        "actor": actor,
        "character": role,
        "show": show,
        "show_year": show_years[0] if show_years else None,
        "year": reference_year,
        "year_1": reference_year - 1,
        "year_2": reference_year - 2
    }

    intents = [
        make_intent("character", actor, dict(base), priority=1),
        make_intent("era", actor, dict(base), priority=2)
    ]

    if analysis.get("deceased"):

        final_year = analysis.get("final_year")

        intents.append(make_intent(
            "later_life", actor,
            {**base, "final_year": (final_year - 1) if final_year else None},
            priority=2
        ))

    else:
        intents.append(make_intent("current", actor, dict(base), priority=2))

    # ---------- script-driven intents ----------
    merged = {}

    for fact in analysis.get("facts", []):

        category = fact["category"]

        if category not in CATEGORIES or category in {"then", "character", "current", "later_life", "manual"}:
            continue

        subject = fact["subject"].casefold()

        # The show itself is already covered by the standard intents.
        if subject in {show.casefold(), role.casefold()} - {""}:
            continue

        key = (category, subject)

        if key in merged:
            existing = merged[key]
            for slot, value in fact["slots"].items():
                existing["slots"].setdefault(slot, value)
            continue

        merged[key] = {**fact, "slots": dict(fact["slots"])}

    counts = {}

    for fact in merged.values():

        category = fact["category"]

        if counts.get(category, 0) >= CATEGORY_LIMITS.get(category, 3):
            continue

        counts[category] = counts.get(category, 0) + 1

        intents.append(make_intent(
            category, actor,
            {**base, **fact["slots"]},
            evidence=fact.get("evidence", ""),
            priority=CATEGORIES[category]["order"] + 2
        ))

    return intents


def manual_intent(query, person=""):
    """A single editor-typed query, searched as-is."""

    params = {"query": query, "actor": person}

    return make_intent("manual", person, params, priority=1)
