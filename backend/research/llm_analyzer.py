"""
Optional AI script understanding (Claude).

Claude reads one cast section and returns *facts* - category plus the
entities involved - in the same shape as fact_extractor.py. It never
writes search queries: the template library does that, so the query
wording stays controlled and validated.

Responses are cached per section, so re-opening or re-running a
project never pays for the same analysis twice.
"""

import hashlib
import json

import db
from config import CLAUDE_MODEL, llm_available


PROMPT_VERSION = "facts-v1"

FACT_CATEGORIES = [
    "career", "relationship", "family", "transformation", "event",
    "controversy", "interview", "scene", "location", "detail"
]

SYSTEM_PROMPT = """You analyse scripts for "Then & Now" YouTube videos about actors.
For one cast member's section you list the distinct VISUAL research subjects: things an
editor could find a real photograph of. You never write search queries.

Categories:
- career: another film/show/project (project, optional role = character played there),
  a named co-star (costar), or a kind of work such as "music documentaries" (topic).
- relationship: spouse/partner. partner = full name if given; relation_word = husband,
  wife, partner, fiance, girlfriend or boyfriend.
- family: children, parents, siblings. family_member = name if given; family_relation =
  son, daughter, children, father...
- transformation: weight loss, illness, sobriety, visible change. change = short term
  ("weight loss", "breast cancer"); set is_visible_change for appearance changes.
- event: a specific occasion - award (use its name, e.g. "Emmy"), wedding, divorce,
  reunion, charity work, honour.
- controversy: the ACTUAL incident ("assault", "DUI arrest", "lawsuit with HBO"),
  never the word "controversy" or "scandal".
- interview: a specific interview or appearance; outlet = publication or show name.
- scene: a specific moment in the original show/film; scene_detail = 1-4 word description.
- location: a real place tied to the actor or the production.
- detail: any other concrete, photographable detail specific to this script
  (a hobby, a pet, an allergy, a business).

Rules:
- Only facts about the actor's own life, or their family seen with them. A relative's
  illness or crime is a family fact, not the actor's transformation/controversy.
- Entity values are short names or noun phrases (max 5 words), copied accurately from the
  script, never sentences. Use full names for people.
- Skip pure storytelling with nothing visual ("She called it a military operation").
- One sentence can hold several facts; one fact per distinct subject.
- Do not include the original show/character itself: that is researched separately.
- Leave unused fields as "" and event_year as 0.
- deceased = true only if the section says this actor has died; final_year = year of death
  or 0."""

STRING_FIELDS = [
    "subject", "evidence", "partner", "relation_word", "family_member", "family_relation",
    "project", "role", "costar", "topic", "change", "event", "outlet", "scene_detail",
    "location", "detail"
]

SCHEMA = {
    "type": "object",
    "properties": {
        "deceased": {"type": "boolean"},
        "final_year": {"type": "integer"},
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": FACT_CATEGORIES},
                    **{field: {"type": "string"} for field in STRING_FIELDS},
                    "is_visible_change": {"type": "boolean"},
                    "event_year": {"type": "integer"}
                },
                "required": ["category", *STRING_FIELDS, "is_visible_change", "event_year"],
                "additionalProperties": False
            }
        }
    },
    "required": ["deceased", "final_year", "facts"],
    "additionalProperties": False
}


class AnalysisUnavailable(Exception):
    pass


def cache_key(actor, character, show, section):

    raw = "\n".join([PROMPT_VERSION, CLAUDE_MODEL, actor, character or "", show or "", section])

    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def call_claude(user_message):

    import anthropic

    client = anthropic.Anthropic()

    request = dict(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_message}],
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}}
    )

    try:
        # If a request is declined by a safety classifier, the API
        # retries it on a fallback model inside the same call.
        response = client.beta.messages.create(
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            **request
        )
    except anthropic.BadRequestError:
        response = client.messages.create(**request)

    if response.stop_reason == "refusal":
        raise AnalysisUnavailable("the model declined this section")

    text = next((block.text for block in response.content if block.type == "text"), "")

    return json.loads(text)


def to_facts(data):
    """Convert the model's flat fact records into the shared fact shape."""

    facts = []

    for item in data.get("facts", []):

        category = item.get("category")

        if category not in FACT_CATEGORIES:
            continue

        slots = {
            field: item[field].strip()
            for field in STRING_FIELDS[2:]
            if isinstance(item.get(field), str) and item[field].strip()
        }

        if item.get("event_year"):
            slots["event_year"] = item["event_year"]

        if category == "transformation" and item.get("is_visible_change"):
            slots["visual_change"] = slots.get("change", "")

        subject = (
            item.get("subject")
            or slots.get("partner") or slots.get("project") or slots.get("event")
            or slots.get("topic") or slots.get("change") or ""
        ).strip()

        if not subject:
            continue

        facts.append({
            "category": category,
            "subject": subject,
            "slots": slots,
            "evidence": item.get("evidence", "")
        })

    return facts


def analyze_section(actor, character, section, show="", show_years=None):
    """
    Returns {"facts", "deceased", "final_year", "no_visual"} like
    fact_extractor.extract_facts, or raises AnalysisUnavailable.
    """

    if not llm_available():
        raise AnalysisUnavailable("no Anthropic API key configured")

    key = cache_key(actor, character, show, section)

    row = db.query_one("SELECT response FROM llm_cache WHERE cache_key = ?", (key,))

    if row:
        data = json.loads(row["response"])

    else:

        years = ", ".join(str(y) for y in show_years or [])

        message = (
            f"Production: {show or 'unknown'}{f' ({years})' if years else ''}\n"
            f"Actor: {actor}\n"
            f"Character: {character or 'unknown'}\n\n"
            f"Section:\n{section}"
        )

        try:
            data = call_claude(message)
        except AnalysisUnavailable:
            raise
        except Exception as error:
            raise AnalysisUnavailable(str(error)) from error

        db.execute(
            "INSERT OR REPLACE INTO llm_cache (cache_key, model, response, created_at) VALUES (?, ?, ?, ?)",
            (key, CLAUDE_MODEL, json.dumps(data), db.now())
        )

    return {
        "facts": to_facts(data),
        "deceased": bool(data.get("deceased")),
        "final_year": data.get("final_year") or None,
        "no_visual": []
    }
