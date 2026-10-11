"""
Projects: script -> cast -> research plan, stored centrally.
"""

import re
from datetime import date

import db
from config import (
    DEFAULT_CACHE_DAYS,
    DEFAULT_IMAGES_PER_SOURCE,
    DEFAULT_MIN_HEIGHT,
    DEFAULT_MIN_WIDTH,
    DEFAULT_QUERIES_PER_INTENT,
    llm_available
)
from parser.section_parser import extract_sections
from research.entity_extractor import extract_production
from research.query_generator import generate_queries
from research.query_templates import CATEGORIES, THEN_NOW_CATEGORIES
from research.research_tasks import build_research_tasks
from research.then_now import build_then_now_tasks
from research.query_validator import fold
from research.visual_intent import manual_intent, playable_character
from search.sources import default_source_settings, normalise_source_settings


RESEARCH_MODES = ("detailed", "then_now")


# --------------------------------------------------
# SETTINGS
# --------------------------------------------------

def default_settings(editor_settings=None):

    settings = {
        "images_per_source": DEFAULT_IMAGES_PER_SOURCE,
        "sources": default_source_settings(),
        "identity": True,
        "dedupe": True,
        "min_size": True,
        "min_width": DEFAULT_MIN_WIDTH,
        "min_height": DEFAULT_MIN_HEIGHT,
        "queries_per_intent": DEFAULT_QUERIES_PER_INTENT,
        "cache_days": DEFAULT_CACHE_DAYS,
        "use_exclusions": True,
        "analyzer": "ai" if llm_available() else "rules",
        "reference_year": date.today().year
    }

    if editor_settings:
        settings.update({k: v for k, v in editor_settings.items() if k in settings})

    settings["sources"] = normalise_source_settings(settings["sources"])

    return settings


def clamp(value, low, high, default):

    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def settings_from_form(form, base=None):
    """Read the New Project / settings form into a settings dict."""

    settings = dict(base or default_settings())

    settings["images_per_source"] = clamp(form.get("images_per_source"), 1, 200, settings["images_per_source"])
    settings["queries_per_intent"] = clamp(form.get("queries_per_intent"), 1, 8, settings["queries_per_intent"])
    settings["min_width"] = clamp(form.get("min_width"), 0, 4000, settings["min_width"])
    settings["min_height"] = clamp(form.get("min_height"), 0, 4000, settings["min_height"])
    settings["cache_days"] = clamp(form.get("cache_days"), 0, 365, settings["cache_days"])
    settings["reference_year"] = clamp(form.get("reference_year"), 1990, 2100, settings["reference_year"])

    for flag in ("identity", "dedupe", "min_size", "use_exclusions"):
        settings[flag] = form.get(flag) == "on"

    if form.get("analyzer") in {"rules", "ai"}:
        settings["analyzer"] = form.get("analyzer")

    # "source_order" lists every source id in priority order;
    # checked boxes arrive as "source_<id>".
    order = [s for s in (form.get("source_order") or "").split(",") if s]

    if order:
        settings["sources"] = normalise_source_settings([
            {"id": source_id, "enabled": form.get(f"source_{source_id}") == "on"}
            for source_id in order
        ])

    return settings


def editor_settings(editor):

    if not editor:
        return {}

    row = db.query_one("SELECT settings_json FROM editors WHERE name = ?", (editor,))

    return db.loads(row["settings_json"]) if row else {}


def save_editor_settings(editor, settings):
    """Remember an editor's source order / defaults for their next project."""

    if not editor:
        return

    keep = {
        key: settings[key]
        for key in ("images_per_source", "sources", "identity", "dedupe", "min_size",
                    "min_width", "min_height", "queries_per_intent", "cache_days",
                    "use_exclusions", "analyzer")
    }

    db.execute(
        """
        INSERT INTO editors (name, settings_json, created_at) VALUES (?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET settings_json = excluded.settings_json
        """,
        (editor, db.dumps(keep), db.now())
    )


# --------------------------------------------------
# PROJECTS
# --------------------------------------------------

def create_project(name, mode, settings, editor, script_text=None, research_mode="detailed"):
    """
    `mode` is how the project was started (script | manual);
    `research_mode` is the research workflow (detailed | then_now),
    stored explicitly and never changed afterwards.
    """

    if research_mode not in RESEARCH_MODES:
        raise ValueError(f"unknown research mode: {research_mode}")

    if research_mode == "then_now" and mode != "script":
        raise ValueError("Then & Now Research projects start from a script")

    return db.insert(
        "projects",
        name=name.strip() or "Untitled project",
        mode=mode,
        research_mode=research_mode,
        created_by=editor,
        created_at=db.now(),
        settings_json=db.dumps(settings),
        script_text=script_text,
        status="draft"
    )


def get_project(project_id):

    row = db.query_one("SELECT * FROM projects WHERE id = ?", (project_id,))

    if not row:
        return None

    project = dict(row)
    project["settings"] = default_settings(db.loads(row["settings_json"]))
    project["years"] = db.loads(row["production_years"], [])

    return project


def update_settings(project_id, settings):
    db.execute("UPDATE projects SET settings_json = ? WHERE id = ?", (db.dumps(settings), project_id))


def list_projects(research_modes=None):
    """Projects, newest first; only the given research modes when listed."""

    where, params = "", ()

    if research_modes is not None:

        if not research_modes:
            return []

        where = f"WHERE p.research_mode IN ({','.join('?' for _ in research_modes)})"
        params = tuple(research_modes)

    return db.query(
        f"""
        SELECT p.*,
            (SELECT COUNT(*) FROM cast_members c WHERE c.project_id = p.id) AS cast_count,
            (SELECT COUNT(*) FROM results r
                WHERE r.project_id = p.id AND r.is_primary = 1 AND r.hidden_reason IS NULL) AS result_count
        FROM projects p
        {where}
        ORDER BY p.id DESC
        """,
        params
    )


def delete_project(project_id):
    db.execute("DELETE FROM projects WHERE id = ?", (project_id,))


# --------------------------------------------------
# LEARNED TEMPLATE STATISTICS
# --------------------------------------------------

def template_stats():
    """
    {template_id: {"rated", "useful_rate"}} from editor feedback on
    every project. "Selected" and "useful" both count as useful.
    """

    stats = {}

    for row in db.query("SELECT found_by, verdict FROM feedback"):

        for entry in db.loads(row["found_by"], []):

            template_id = entry.get("template_id")

            if not template_id:
                continue

            item = stats.setdefault(template_id, {"useful": 0, "rated": 0})

            item["rated"] += 1

            if row["verdict"] in {"selected", "useful"}:
                item["useful"] += 1

    for item in stats.values():
        item["useful_rate"] = item["useful"] / item["rated"] if item["rated"] else 0

    return stats


# --------------------------------------------------
# SCRIPT ANALYSIS
# --------------------------------------------------

def store_plan(cast_member_id, plan):
    """Write a cast member's intents and queries."""

    db.execute("DELETE FROM intents WHERE cast_member_id = ?", (cast_member_id,))

    for position, intent in enumerate(plan["intents"]):

        intent_id = db.insert(
            "intents",
            cast_member_id=cast_member_id,
            position=position,
            category=intent["category"],
            label=intent["label"],
            goal=intent["goal"],
            evidence=intent.get("evidence", ""),
            params_json=db.dumps({
                "kind": intent["kind"],
                "params": intent["params"],
                "subject_terms": intent["subject_terms"],
                "conflict_terms": intent["conflict_terms"]
            }),
            enabled=1
        )

        rows = [
            (intent_id, index, q["text"], q["template_id"], "accepted", "", 1)
            for index, q in enumerate(intent["queries"])
        ] + [
            (intent_id, 100 + index, q["text"], q["template_id"], "rejected", "; ".join(q["reasons"]), 0)
            for index, q in enumerate(intent["rejected"])
        ]

        db.executemany(
            """
            INSERT INTO queries (intent_id, position, text, template_id, status, reasons, enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows
        )


def analyze_script(project_id, text):
    """
    Identify the production, the cast, each cast member's section,
    and build the research plan. Returns the number of cast members.
    """

    project = get_project(project_id)
    settings = project["settings"]

    production = extract_production(text)

    sections, _ = extract_sections(text)

    db.execute(
        """
        UPDATE projects SET script_text = ?, production_title = ?, production_years = ?,
            analyzer = ?, status = 'planned'
        WHERE id = ?
        """,
        (text, production["title"], db.dumps(production["years"]), settings["analyzer"], project_id)
    )

    db.execute("DELETE FROM cast_members WHERE project_id = ?", (project_id,))

    stats = template_stats()

    # The project's stored mode picks the planner; the two never mix.
    planner = build_then_now_tasks if project["research_mode"] == "then_now" else build_research_tasks

    for position, person in enumerate(sections):

        plan = planner(
            person["actor"],
            person["character"],
            person["section"],
            show=production["title"],
            show_years=production["years"],
            reference_year=settings["reference_year"],
            queries_per_intent=settings["queries_per_intent"],
            use_ai=settings["analyzer"] == "ai",
            template_stats=stats
        )

        cast_member_id = db.insert(
            "cast_members",
            project_id=project_id,
            position=position,
            actor=person["actor"],
            character=person["character"],
            section_text=person["section"],
            notes_json=db.dumps({
                "analyzer": plan["analyzer"],
                "analyzer_error": plan.get("analyzer_error"),
                "no_visual": plan["no_visual"],
                "entities": plan["entities"]
            }),
            enabled=1
        )

        store_plan(cast_member_id, plan)

    return len(sections)


def guess_person(query):
    """
    The name at the start of a manual query: "John Stamos wife" and
    "John Stamos Full House" -> "John Stamos", "Michael J. Fox 2026" ->
    "Michael J. Fox". Most names are two words; a middle initial or a
    third all-name word is only taken when it is clearly part of it.
    """

    words = query.split()

    if len(words) < 2 or not all(re.match(r"^[A-Z][\w'’.-]*$", w) for w in words[:2]):
        return ""

    # "Michael J. Fox": a middle initial always continues the name.
    if re.fullmatch(r"[A-Z]\.", words[1]) and len(words) > 2:
        return " ".join(words[:3])

    return " ".join(words[:2])


def find_named_cast_member(project_id, query):
    """
    The cast member a query is about, by actor or character name, in any
    letter case: "mel blanc love life" -> Mel Blanc. Longest name wins,
    so "Michael J. Fox" beats a cast member called "Michael".
    """

    folded = f" {fold(query)} "

    best = None

    for row in db.query(
        "SELECT id, actor, character FROM cast_members WHERE project_id = ?", (project_id,)
    ):

        for name in (row["actor"], playable_character(row["character"] or "")):

            key = fold(name)

            if len(key.split()) >= 2 or (key and len(key) > 3 and name == row["character"]):

                if f" {key} " in folded and (best is None or len(key) > best[1]):
                    best = (row["id"], len(key))

    return best[0] if best else None


def add_manual_search(project_id, query, person="", cast_member_id=None):
    """
    Add an editor-typed query and file it under the person it is about.

      1. a typed "person" field wins;
      2. otherwise a cast member named in the query ("mel blanc love life");
      3. otherwise another name at the start of the query gets its own entry;
      4. otherwise the cast member being viewed, with their name added to
         the query ("love life" on Mel Blanc's page -> "Mel Blanc love life").

    Returns (cast_member_id, intent_id).
    """

    query = re.sub(r"\s+", " ", query).strip()

    viewed_id = cast_member_id
    cast_member_id = None

    if not person.strip():
        cast_member_id = find_named_cast_member(project_id, query)

    if cast_member_id is None and not person.strip() and not guess_person(query) and viewed_id:

        row = db.query_one(
            "SELECT id, actor FROM cast_members WHERE id = ? AND project_id = ?",
            (viewed_id, project_id)
        )

        if not row:
            raise ValueError("unknown cast member")

        cast_member_id = row["id"]
        query = f"{row['actor']} {query}"

    if cast_member_id is not None:

        person = db.query_one("SELECT actor FROM cast_members WHERE id = ?", (cast_member_id,))["actor"]

    else:

        person = person.strip() or guess_person(query) or query

        existing = db.query_one(
            "SELECT id FROM cast_members WHERE project_id = ? AND lower(actor) = lower(?)",
            (project_id, person)
        )

        if existing:
            cast_member_id = existing["id"]
        else:
            count = db.query_one(
                "SELECT COUNT(*) AS n FROM cast_members WHERE project_id = ?", (project_id,)
            )["n"]

            cast_member_id = db.insert(
                "cast_members", project_id=project_id, position=count,
                actor=person, character="", section_text="", notes_json="{}", enabled=1
            )

    intent = manual_intent(query, person)

    accepted, _ = generate_queries(intent)

    position = db.query_one(
        "SELECT COALESCE(MAX(position), -1) + 1 AS n FROM intents WHERE cast_member_id = ?",
        (cast_member_id,)
    )["n"]

    intent_id = db.insert(
        "intents",
        cast_member_id=cast_member_id,
        position=position,
        category="manual",
        label=query,
        goal=f"Editor search: {query}",
        evidence="",
        params_json=db.dumps({
            "kind": "manual", "params": intent["params"],
            "subject_terms": [], "conflict_terms": []
        }),
        enabled=1
    )

    for index, entry in enumerate(accepted):
        db.insert(
            "queries", intent_id=intent_id, position=index, text=entry["text"],
            template_id=entry["template_id"], status="accepted", reasons="", enabled=1
        )

    return cast_member_id, intent_id


def add_custom_query(intent_id, text):
    """An editor-written extra query for an existing intent."""

    text = re.sub(r"\s+", " ", text or "").strip()

    if not text:
        return None

    position = db.query_one(
        "SELECT COALESCE(MAX(position), -1) + 1 AS n FROM queries WHERE intent_id = ? AND position < 100",
        (intent_id,)
    )["n"]

    return db.insert(
        "queries", intent_id=intent_id, position=position, text=text,
        template_id="editor.custom", status="accepted", reasons="", enabled=1
    )


def add_then_now_search(project_id, cast_member_id, category, text):
    """
    Then & Now mode's extra search: the editor's query joins the Then or
    Now research of the cast member being viewed, so results stay in the
    two categories. The actor's name is added when the query lacks it.
    Returns the intent id, or None when nothing can be added.
    """

    if category not in THEN_NOW_CATEGORIES:
        raise ValueError(f"not a Then & Now category: {category}")

    row = db.query_one(
        """
        SELECT i.id, c.actor FROM intents i JOIN cast_members c ON c.id = i.cast_member_id
        WHERE c.project_id = ? AND c.id = ? AND i.category = ?
        ORDER BY i.position LIMIT 1
        """,
        (project_id, cast_member_id, category)
    )

    text = re.sub(r"\s+", " ", text or "").strip()

    if not row or not text:
        return None

    if f" {fold(row['actor'])} " not in f" {fold(text)} ":
        text = f"{row['actor']} {text}"

    existing = db.query_one(
        "SELECT id FROM queries WHERE intent_id = ? AND lower(text) = lower(?)", (row["id"], text)
    )

    if existing:
        db.execute("UPDATE queries SET enabled = 1, status = 'accepted' WHERE id = ?", (existing["id"],))
    else:
        add_custom_query(row["id"], text)

    return row["id"]


# --------------------------------------------------
# PLAN FOR DISPLAY
# --------------------------------------------------

def load_plan(project_id):
    """Cast members -> intents -> queries, ready for the templates."""

    cast = []

    for member in db.query(
        "SELECT * FROM cast_members WHERE project_id = ? ORDER BY position", (project_id,)
    ):

        intents = []

        for intent in db.query(
            "SELECT * FROM intents WHERE cast_member_id = ? ORDER BY position", (member["id"],)
        ):

            queries = [
                dict(q) for q in db.query(
                    "SELECT * FROM queries WHERE intent_id = ? ORDER BY position", (intent["id"],)
                )
            ]

            intents.append({
                **dict(intent),
                "category_label": CATEGORIES.get(intent["category"], {}).get("label", intent["category"]),
                "accepted": [q for q in queries if q["status"] == "accepted"],
                "rejected": [q for q in queries if q["status"] == "rejected"]
            })

        cast.append({**dict(member), "notes": db.loads(member["notes_json"]), "intents": intents})

    return cast
