"""
Visual research categories and the query template library.

The script analysis decides WHICH category applies and WHICH entities
fill the slots; the actual wording always comes from the templates
below. Queries are never free text copied from the script.

Slots use str.format names. A template is only used when every slot
it names has a value for the intent, so e.g. "{actor} {partner}" is
skipped when the script never names the partner.
"""


# --------------------------------------------------
# CATEGORIES
# --------------------------------------------------
#
# A category is the image PURPOSE: why the script needs the picture
# (as opposed to the source, which is where it was found). It is set on
# the search intent when the queries are generated, and every result
# inherits it through its intent.
#
# order    -- display order on the results page and the purpose bar
# fresh    -- results go stale quickly; cached for fewer days
# exclude  -- terms excluded where the source supports it; a query
#             control, never a filter applied to results
#
# "Then" and "Now" are separate requirements, each searched on its own.
# Nothing ever asks for a ready-made "then and now" comparison image.

CATEGORIES = {
    "manual": {"label": "Extra Searches", "order": 0},
    "then": {
        "label": "Then", "order": 1,
        "exclude": ["then and now", "fan art"]
    },
    "current": {
        "label": "Now", "order": 2, "fresh": True,
        "exclude": ["then and now"]
    },
    "later_life": {
        "label": "Later Life / Passing", "order": 2,
        "exclude": ["then and now"]
    },
    "character": {
        "label": "Character / Role", "order": 3,
        "exclude": ["then and now", "fan art"]
    },
    "relationship": {"label": "Love Life", "order": 4},
    "family": {"label": "Family", "order": 5},
    "career": {"label": "Career", "order": 6},
    "transformation": {"label": "Health / Transformation", "order": 7},
    "event": {"label": "Specific Event", "order": 8},
    "controversy": {"label": "Controversy", "order": 9},
    "interview": {"label": "Interview", "order": 10, "fresh": True},
    "scene": {"label": "Scene", "order": 11},
    "location": {"label": "Location", "order": 12},
    "detail": {"label": "Script-specific Detail", "order": 13},

    # Then & Now Research mode: exactly two categories per cast member.
    # Kept apart from the Detailed Research categories above, so neither
    # mode's results, cache entries or learned statistics mix with the
    # other's. "Then" here is the actor IN the role on screen.
    "tn_then": {
        "label": "Then", "order": 1, "mode": "then_now",
        "exclude": ["then and now", "before and after", "fan art"]
    },
    "tn_now": {
        "label": "Now", "order": 2, "mode": "then_now", "fresh": True,
        "exclude": ["then and now", "before and after"]
    }
}

# Categories of the Then & Now Research mode, in display order.
THEN_NOW_CATEGORIES = ("tn_then", "tn_now")


def category_label(category):
    return CATEGORIES.get(category, {}).get("label", category.replace("_", " ").title())


# --------------------------------------------------
# TEMPLATE LIBRARY
# --------------------------------------------------
#
# Listed best-first. Learned editor feedback can reorder them
# (see query_generator.order_templates).

TEMPLATES = {

    # Actor in the role: character stills, promo stills, cast photos.
    "character": [
        ("char.actor_character", "{actor} {character}"),
        ("char.actor_character_show", "{actor} {character} {show}"),
        ("char.actor_as_character", "{actor} as {character}"),
        ("char.character_show", "{character} {show}"),
        ("char.actor_show", "{actor} {show}"),
        ("char.actor_show_scene", "{actor} {show} scene"),
        ("char.actor_show_cast", "{actor} {show} cast")
    ],

    # The actor as they looked while the show was made.
    "era": [
        ("era.actor_show_year", "{actor} {show} {show_year}"),
        ("era.actor_year", "{actor} {show_year}"),
        ("era.actor_show_premiere", "{actor} {show} premiere"),
        ("era.actor_show_behind", "{actor} {show} behind the scenes")
    ],

    # Real, recent photographs. Earlier years are kept as fallbacks
    # because not every actor has been photographed this year.
    "current": [
        ("now.year", "{actor} {year}"),
        ("now.prev_year", "{actor} {year_1}"),
        ("now.recent", "{actor} recent"),
        ("now.prev_year_2", "{actor} {year_2}"),
        ("now.recent_appearance", "{actor} recent appearance"),
        ("now.interview_year", "{actor} interview {year}"),
        ("now.red_carpet", "{actor} red carpet {year_1}"),
        ("now.latest", "{actor} latest")
    ],

    "later_life": [
        ("later.final_year", "{actor} {final_year}"),
        ("later.later_years", "{actor} later years"),
        ("later.final_appearance", "{actor} final public appearance"),
        ("later.last_photo", "{actor} last photo")
    ],

    "career": [
        ("career.project", "{actor} {project}"),
        ("career.project_character", "{actor} {project} {role}"),
        ("career.project_cast", "{actor} {project} cast"),
        ("career.project_premiere", "{actor} {project} premiere"),
        ("career.project_interview", "{actor} {project} interview"),
        ("career.topic", "{actor} {topic}"),
        ("career.topic_year", "{actor} {topic} {event_year}"),
        ("career.topic_interview", "{actor} {topic} interview"),
        ("career.costar", "{actor} {costar}"),
        ("career.costar_show", "{actor} {costar} {show}")
    ],

    "relationship": [
        ("rel.partner", "{actor} {partner}"),
        ("rel.word_partner", "{actor} {relation_word} {partner}"),
        ("rel.partner_couple", "{actor} {partner} couple"),
        ("rel.partner_event", "{actor} {partner} event"),
        ("rel.partner_wedding", "{actor} {partner} wedding {event_year}"),
        ("rel.partner_red_carpet", "{actor} {partner} red carpet"),
        ("rel.word", "{actor} {relation_word}")
    ],

    "family": [
        ("family.member", "{actor} {family_member}"),
        ("family.relation_member", "{actor} {family_relation} {family_member}"),
        ("family.family", "{actor} family"),
        ("family.children", "{actor} children"),
        ("family.relation", "{actor} {family_relation}"),
        ("family.photo", "{actor} family photo")
    ],

    "transformation": [
        ("trans.change", "{actor} {change}"),
        ("trans.change_year", "{actor} {change} {event_year}"),
        ("trans.change_interview", "{actor} {change} interview"),
        ("trans.before_after", "{actor} {visual_change} before after"),
        ("trans.transformation", "{actor} {visual_change} transformation")
    ],

    "event": [
        ("event.event", "{actor} {event}"),
        ("event.event_year", "{actor} {event} {event_year}"),
        ("event.event_interview", "{actor} {event} interview"),
        ("event.event_show", "{actor} {show} {event}")
    ],

    # Always the actual incident, never the word "controversy".
    "controversy": [
        ("contro.event", "{actor} {event}"),
        ("contro.event_interview", "{actor} {event} interview"),
        ("contro.speaks_about", "{actor} speaks about {event}"),
        ("contro.event_year", "{actor} {event} {event_year}")
    ],

    "interview": [
        ("interview.outlet", "{actor} {outlet} interview"),
        ("interview.topic", "{actor} {topic} interview"),
        ("interview.year", "{actor} interview {event_year}"),
        ("interview.current", "{actor} interview {year}")
    ],

    "scene": [
        ("scene.actor_character_detail", "{actor} {character} {scene_detail}"),
        ("scene.character_show_detail", "{character} {show} {scene_detail}"),
        ("scene.actor_show_detail", "{actor} {show} {scene_detail}"),
        ("scene.actor_character_show", "{actor} {character} {show} scene"),
        ("scene.character_show", "{character} {show} scene")
    ],

    "location": [
        ("loc.location", "{actor} {location}"),
        ("loc.show_location", "{actor} {show} {location}"),
        ("loc.show_filming", "{show} {location} filming")
    ],

    "detail": [
        ("detail.detail", "{actor} {detail}"),
        ("detail.detail_interview", "{actor} {detail} interview"),
        ("detail.detail_year", "{actor} {detail} {event_year}")
    ],

    "manual": [
        ("manual.query", "{query}")
    ],

    # ---------- Then & Now Research mode ----------
    #
    # Own template ids ("tn."), so editor feedback on this mode trains
    # this mode's query order only.

    # THEN: the actor portraying the character in the original production.
    "tn_then": [
        ("tn.then.actor_character", "{actor} {character}"),
        ("tn.then.actor_show_character", "{actor} {show} {character}"),
        ("tn.then.actor_as_character", "{actor} as {character}"),
        ("tn.then.character_show", "{character} {show}"),
        ("tn.then.actor_show", "{actor} {show}"),
        ("tn.then.actor_show_still", "{actor} {show} still"),
        ("tn.then.actor_show_year", "{actor} {show} {show_year}"),
        ("tn.then.actor_show_cast", "{actor} {show} cast")
    ],

    # NOW: recent real-life photographs; earlier years are fallbacks.
    "tn_now": [
        ("tn.now.year", "{actor} {year}"),
        ("tn.now.prev_year", "{actor} {year_1}"),
        ("tn.now.recent_appearance", "{actor} recent appearance"),
        ("tn.now.recent_portrait", "{actor} recent portrait"),
        ("tn.now.recent_interview", "{actor} recent interview"),
        ("tn.now.red_carpet", "{actor} red carpet {year_1}"),
        ("tn.now.prev_year_2", "{actor} {year_2}")
    ],

    # NOW for an actor who has died: their final years.
    "tn_now_later": [
        ("tn.later.final_year", "{actor} {final_year}"),
        ("tn.later.later_years", "{actor} later years"),
        ("tn.later.final_appearance", "{actor} final public appearance"),
        ("tn.later.last_photo", "{actor} last photo")
    ],

    # Optional, inside NOW: the actor with a partner the script names.
    "tn_now_partner": [
        ("tn.now.partner", "{actor} {partner}")
    ]
}


# Templates whose query legitimately leaves the actor's name out.
WITHOUT_ACTOR = {
    "char.character_show", "scene.character_show_detail",
    "scene.character_show", "loc.show_filming", "manual.query",
    "tn.then.character_show"
}

# The optional relationship query of the Then & Now mode. It only ever
# fills a small share of the Now results (see pipeline.PARTNER_SHARE).
PARTNER_TEMPLATE = "tn.now.partner"


def templates_for(intent_kind):
    """Template list for an intent kind (kind "era" is the "then" purpose)."""

    return TEMPLATES.get(intent_kind, [])
