"""
Then & Now Research mode: the research plan for one cast member.

Much narrower than Detailed Research (research_tasks.py). The script
only establishes who the actor is, which character they played and in
what production. Every cast member gets exactly two research intents:

    THEN  (tn_then)  the actor portraying the character in the show
    NOW   (tn_now)   recent real-life photographs of the actor

No topic in the script (career, scandals, family, events) becomes a
search of its own. The one optional extra is a single "actor + partner"
query inside NOW when the script names a partner; it is never a third
category and the pipeline caps its share of the NOW results.

Queries come from the "tn_*" templates and pass the same validator as
Detailed Research, so nothing asks for a ready-made then-and-now
comparison graphic.
"""

from datetime import date

from .query_generator import generate_queries
from .research_tasks import analyse
from .visual_intent import playable_character


# Terms that show a query is about the intended subject.
THEN_SUBJECTS = ["character", "show"]
NOW_SUBJECTS = ["year", "year_1", "year_2", "recent", "red carpet"]
LATER_SUBJECTS = ["final_year", "later", "final", "last"]

# Terms from the other era, which would pull in the wrong photographs.
THEN_CONFLICTS = ["year", "year_1", "year_2", "recent", "latest"]
NOW_CONFLICTS = ["show", "character"]


def terms(names, params):
    """Slot values for slot names; other words are kept literally."""

    found = []

    for name in names:

        if name in params:
            if params[name] not in (None, ""):
                found.append(str(params[name]))
        else:
            found.append(name)

    return found


def intent(kind, category, label, goal, params, subjects, conflicts):

    subject_terms = terms(subjects, params)

    # A recent show's year can equal a "now" year; that is not a conflict.
    folded = {s.casefold() for s in subject_terms}

    return {
        "kind": kind,
        "category": category,
        "label": label,
        "goal": goal,
        "evidence": "",
        "params": params,
        "subject_terms": subject_terms,
        "conflict_terms": [t for t in terms(conflicts, params) if t.casefold() not in folded],
        "priority": 1 if category == "tn_then" else 2
    }


def named_partner(analysis):
    """The first partner the script names for this actor, or ""."""

    for fact in analysis.get("facts", []):
        if fact.get("category") == "relationship" and (fact.get("slots") or {}).get("partner"):
            return fact["slots"]["partner"]

    return ""


def build_then_now_tasks(
    actor,
    character,
    section,
    show="",
    show_years=None,
    reference_year=None,
    queries_per_intent=3,
    use_ai=False,
    template_stats=None
):
    """
    Same shape as research_tasks.build_research_tasks, always with
    exactly two intents: [THEN, NOW].
    """

    reference_year = reference_year or date.today().year

    # Only used for: has the actor died, and is a partner named.
    analysis = analyse(actor, character, section, show, show_years, use_ai)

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

    # ---------- THEN ----------
    if role:
        then_label = f"{actor} as {role}"
    else:
        then_label = f"{actor} in {show}" if show else actor

    then_intent = intent(
        "tn_then", "tn_then", then_label,
        f"Original images of {actor} playing {role or 'their role'} in {show or 'the production'}: "
        "production stills, promotional and cast photos",
        dict(base), THEN_SUBJECTS, THEN_CONFLICTS
    )

    # ---------- NOW ----------
    deceased = bool(analysis.get("deceased"))

    if deceased:
        final_year = analysis.get("final_year")
        now_intent = intent(
            "tn_now_later", "tn_now", f"{actor} in later life",
            f"Real photographs of {actor} from their final years",
            {**base, "final_year": (final_year - 1) if final_year else None},
            LATER_SUBJECTS, NOW_CONFLICTS
        )
    else:
        now_intent = intent(
            "tn_now", "tn_now", f"{actor} today",
            f"Recent real-life photographs of {actor} ({reference_year}, "
            f"or the latest available: {reference_year - 1}, {reference_year - 2})",
            dict(base), NOW_SUBJECTS, NOW_CONFLICTS
        )

    seen_keys = set()

    for item in (then_intent, now_intent):

        item["queries"], item["rejected"] = generate_queries(
            item,
            queries_per_intent=max(1, queries_per_intent),
            seen_keys=seen_keys,
            template_stats=template_stats
        )

    # ---------- optional: the actor with a partner the script names ----------
    partner = named_partner(analysis)

    if partner:

        partner_intent = intent(
            "tn_now_partner", "tn_now", "", "",
            {**base, "partner": partner}, ["partner"], NOW_CONFLICTS
        )

        accepted, rejected = generate_queries(partner_intent, queries_per_intent=1, seen_keys=seen_keys)

        now_intent["queries"] += accepted
        now_intent["rejected"] += rejected

        if accepted:
            now_intent["goal"] += f"; optionally with {partner}, whom the script names"

    return {
        "actor": actor,
        "character": character,
        "show": show,
        "analyzer": analysis["analyzer"],
        "analyzer_error": analysis.get("analyzer_error"),
        "entities": analysis.get("entities", {}),
        "no_visual": [],
        "intents": [then_intent, now_intent]
    }
