"""
Research plan for one cast member:

    section -> facts (rules or AI) -> search intents -> validated queries

Run directly to inspect what a script would search, without searching:

    cd backend
    python -m research.research_tasks <script.pdf> [--ai] [--json]
"""

import json
import sys

from .fact_extractor import extract_facts
from .llm_analyzer import AnalysisUnavailable, analyze_section
from .query_generator import generate_queries
from .visual_intent import build_intents


def analyse(actor, character, section, show, show_years, use_ai):
    """
    Facts for one section. The AI analyzer is tried first when asked
    for; the rule-based analyzer is always the fallback, and its list
    of storytelling sentences is kept either way.
    """

    rules = extract_facts(actor, character, section, show)

    if not use_ai:
        return {**rules, "analyzer": "rules"}

    try:
        ai = analyze_section(actor, character, section, show, show_years)
    except AnalysisUnavailable as error:
        return {**rules, "analyzer": "rules", "analyzer_error": str(error)}

    return {
        **rules,
        "facts": ai["facts"],
        "deceased": ai["deceased"] or rules["deceased"],
        "final_year": ai["final_year"] or rules["final_year"],
        "analyzer": "ai"
    }


def build_research_tasks(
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
    Returns {
        "actor", "character", "show", "analyzer",
        "entities", "no_visual",
        "intents": [{...intent, "queries": [...], "rejected": [...]}]
    }
    """

    analysis = analyse(actor, character, section, show, show_years, use_ai)

    intents = build_intents(
        actor, character, show, analysis,
        show_years=show_years,
        reference_year=reference_year
    )

    seen_keys = set()

    for intent in intents:

        accepted, rejected = generate_queries(
            intent,
            queries_per_intent=queries_per_intent,
            seen_keys=seen_keys,
            template_stats=template_stats
        )

        intent["queries"] = accepted
        intent["rejected"] = rejected

    return {
        "actor": actor,
        "character": character,
        "show": show,
        "analyzer": analysis["analyzer"],
        "analyzer_error": analysis.get("analyzer_error"),
        "entities": analysis.get("entities", {}),
        "no_visual": analysis.get("no_visual", []),
        "intents": intents
    }


# --------------------------------------------------
# MAIN
# --------------------------------------------------

if __name__ == "__main__":

    from parser.script_parser import extract_text_from_pdf
    from parser.section_parser import extract_sections
    from .entity_extractor import extract_production

    if len(sys.argv) < 2:
        print("Usage: python -m research.research_tasks <script.pdf> [--ai] [--json]")
        sys.exit(1)

    sys.stdout.reconfigure(encoding="utf-8")

    text = extract_text_from_pdf(sys.argv[1])

    production = extract_production(text)

    sections, _ = extract_sections(text)

    plans = [
        build_research_tasks(
            person["actor"],
            person["character"],
            person["section"],
            show=production["title"],
            show_years=production["years"],
            use_ai="--ai" in sys.argv
        )
        for person in sections
    ]

    if "--json" in sys.argv:
        print(json.dumps(plans, indent=2, ensure_ascii=False, default=str))
        sys.exit(0)

    print("=" * 70)
    print("PRODUCTION:", production["title"], production["years"])
    print("=" * 70)

    for plan in plans:

        print(f"\n{plan['actor']} -> {plan['character']}   [{plan['analyzer']}]")
        print("-" * 70)

        for intent in plan["intents"]:

            print(f"  [{intent['category']}] {intent['label']}  —  {intent['goal']}")

            for query in intent["queries"]:
                print(f"        + {query['text']:<55} ({query['template_id']})")

            for query in intent["rejected"]:
                print(f"        x {query['text']:<55} {'; '.join(query['reasons'])}")

        print(f"  no visual subject: {len(plan['no_visual'])} sentences")
