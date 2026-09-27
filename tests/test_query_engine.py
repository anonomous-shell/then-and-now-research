"""
Query intelligence rules from the product blueprint (section 44).

    venv\\Scripts\\python -m unittest discover -s tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

from research.fact_extractor import extract_facts  # noqa: E402
from research.llm_analyzer import to_facts  # noqa: E402
from research.query_generator import generate_queries  # noqa: E402
from research.query_validator import validate  # noqa: E402
from research.research_tasks import build_research_tasks  # noqa: E402
from research.visual_intent import build_intents, make_intent  # noqa: E402


CATZ_SECTION = (
    "She was 34 when Louisa Glasson arrived in Portwenn, and by the middle of the run she "
    "was lobbying writers to let the couple settle. She called it a military operation. "
    "Off camera the juggle was harder, because she was raising a son and a daughter with her "
    "husband, the actor Michael Higgs, whom she met on The Bill. Now 56 and making music "
    "documentaries, she still uses a surname she invented from a doodle of a cat."
)

MCNEICE_SECTION = (
    "Ian McNeice played Bert Large for the whole run of the show, which was filmed in Port Isaac. "
    "In 2017 he spoke openly about his weight loss after losing more than eight stone. "
    "He lives with his partner Cindy and has two children. At 75 he is still working, and he "
    "has played Winston Churchill on stage and screen."
)


def plan_for(actor, character, section, show="Doc Martin", years=(2004,)):
    return build_research_tasks(
        actor, character, section, show=show, show_years=list(years),
        reference_year=2026, queries_per_intent=3
    )


def all_queries(plan):
    return [q["text"] for intent in plan["intents"] for q in intent["queries"]]


def intents_by_category(plan):

    grouped = {}

    for intent in plan["intents"]:
        grouped.setdefault(intent["category"], []).append(intent)

    return grouped


class ScriptDrivenResearch(unittest.TestCase):

    def setUp(self):
        self.catz = plan_for("Caroline Catz", "Louisa Glasson", CATZ_SECTION)
        self.mcneice = plan_for("Ian McNeice", "Bert Large", MCNEICE_SECTION)

    def test_standard_character_and_current_intents(self):

        grouped = intents_by_category(self.catz)
        queries = all_queries(self.catz)

        self.assertIn("character", grouped)
        self.assertIn("current", grouped)
        self.assertIn("Caroline Catz Louisa Glasson", queries)
        self.assertIn("Caroline Catz 2026", queries)
        self.assertIn("Caroline Catz 2025", queries)

    def test_relationship_names_the_actual_partner(self):
        """Rule 5: relationship research must identify the people involved."""

        relationship = intents_by_category(self.catz)["relationship"][0]
        texts = [q["text"] for q in relationship["queries"]]

        self.assertIn("Caroline Catz Michael Higgs", texts)
        self.assertIn("Caroline Catz husband Michael Higgs", texts)

    def test_family_and_career_topics_come_from_the_script(self):

        queries = all_queries(self.catz)

        self.assertIn("Caroline Catz music documentaries", queries)
        self.assertTrue(any(q.startswith("Caroline Catz children") or q == "Caroline Catz family" for q in queries))

    def test_different_cast_members_get_different_research(self):
        """44.21: the script decides which categories exist."""

        mcneice = intents_by_category(self.mcneice)
        catz = intents_by_category(self.catz)

        self.assertIn("transformation", mcneice)
        self.assertNotIn("transformation", catz)
        self.assertIn("Ian McNeice weight loss", all_queries(self.mcneice))
        self.assertIn("Ian McNeice Cindy", all_queries(self.mcneice))
        self.assertIn("Ian McNeice Winston Churchill", all_queries(self.mcneice))

    def test_storytelling_sentences_need_no_image(self):
        """44.19: not every sentence becomes a search."""

        self.assertIn("She called it a military operation.", self.catz["no_visual"])

    def test_no_query_asks_for_then_and_now(self):
        """Rule 3."""

        for query in all_queries(self.catz) + all_queries(self.mcneice):
            self.assertNotRegex(query.lower(), r"then\s*(&|and)\s*now")

    def test_queries_are_short_and_never_copy_sentences(self):
        """Rules 1, 2 and 10."""

        for query in all_queries(self.catz) + all_queries(self.mcneice):
            self.assertLessEqual(len(query.split()), 9, query)
            self.assertNotIn(" was ", f" {query} ")
            self.assertNotIn(" she ", f" {query.lower()} ")

    def test_every_important_intent_has_several_variations(self):
        """Rule 11: multi-query."""

        for intent in self.catz["intents"]:
            if intent["category"] in {"character", "current", "relationship"}:
                self.assertGreaterEqual(len(intent["queries"]), 2, intent["label"])

    def test_queries_include_the_person(self):

        for intent in self.catz["intents"]:
            for query in intent["queries"]:
                if query["template_id"] not in {"char.character_show", "scene.character_show", "loc.show_filming"}:
                    self.assertIn("Caroline Catz", query["text"])

    def test_relatives_events_are_not_the_actors(self):
        """A father's prison sentence is not the actor's controversy."""

        facts = extract_facts(
            "Woody Harrelson", "Haymitch Abernathy",
            "His father, Charles Harrelson, was a convicted contract killer who murdered a "
            "federal judge in 1979 and spent the rest of his life in prison.",
            "The Hunger Games"
        )["facts"]

        self.assertFalse([f for f in facts if f["category"] == "controversy"])
        self.assertTrue([f for f in facts if f["slots"].get("family_member") == "Charles Harrelson"])


class Validator(unittest.TestCase):

    def intent(self, kind, **params):
        base = {"actor": "Caroline Catz", "character": "Louisa Glasson", "show": "Doc Martin",
                "year": 2026, "year_1": 2025, "year_2": 2024, "show_year": 2004}
        return make_intent(kind, "Caroline Catz", {**base, **params})

    def test_rejects_then_and_now(self):
        reasons = validate("Caroline Catz then and now", self.intent("current"), [])
        self.assertTrue(any("Then & Now" in r for r in reasons))

    def test_rejects_name_only(self):
        reasons = validate("Caroline Catz", self.intent("current"), [])
        self.assertTrue(any("too broad" in r for r in reasons))

    def test_rejects_overlong_narrative_queries(self):
        query = "Caroline Catz was 34 when Louisa Glasson arrived in Portwenn and later wanted the couple to settle"
        reasons = validate(query, self.intent("character"), [])
        self.assertIn("query too long", reasons)

    def test_rejects_generic_controversy(self):
        """Rule 7: search the actual event."""
        intent = self.intent("controversy", event="controversy")
        reasons = validate("Caroline Catz controversy", intent, ["actor", "event"])
        self.assertTrue(any("generic" in r for r in reasons))

    def test_current_query_must_not_pull_the_show_era(self):
        reasons = validate("Caroline Catz Doc Martin 2026", self.intent("current"), [])
        self.assertTrue(any("different visual category" in r for r in reasons))

    def test_relationship_query_needs_the_partner(self):
        intent = self.intent("relationship", partner="Michael Higgs", relation_word="husband")
        self.assertEqual(validate("Caroline Catz Michael Higgs", intent, ["actor", "partner"]), [])
        self.assertIn("intended subject missing", validate("Caroline Catz event", intent, ["actor"]))

    def test_narrative_entity_is_rejected(self):
        intent = self.intent("detail", detail="she invented from a doodle")
        reasons = validate("Caroline Catz she invented from a doodle", intent, ["actor", "detail"])
        self.assertTrue(any("storytelling" in r for r in reasons))

    def test_generator_regenerates_from_the_next_template(self):
        """A failing template does not leave the intent without queries."""

        intent = self.intent("career", topic="music documentaries", event_year=None)
        accepted, _ = generate_queries(intent, queries_per_intent=3)

        self.assertTrue(accepted)
        self.assertEqual(accepted[0]["text"], "Caroline Catz music documentaries")

    def test_deceased_actor_gets_later_life_not_current(self):

        intents = build_intents(
            "Heather O'Rourke", "Carol Anne", "Poltergeist",
            {"facts": [], "deceased": True, "final_year": 1988},
            show_years=[1982], reference_year=2026
        )

        categories = {i["category"] for i in intents}

        self.assertIn("later_life", categories)
        self.assertNotIn("current", categories)


class AiAnalysisShape(unittest.TestCase):

    def test_model_output_becomes_intents(self):
        """The AI analyzer's records feed the same template library."""

        facts = to_facts({"facts": [{
            "category": "controversy", "subject": "assault", "evidence": "…",
            "partner": "", "relation_word": "", "family_member": "", "family_relation": "",
            "project": "", "role": "", "costar": "", "topic": "", "change": "",
            "event": "assault", "outlet": "", "scene_detail": "", "location": "", "detail": "",
            "is_visible_change": False, "event_year": 0
        }]})

        intents = build_intents(
            "Katherine Parkinson", "Louisa", "Doc Martin",
            {"facts": facts, "deceased": False}, reference_year=2026
        )

        controversy = next(i for i in intents if i["category"] == "controversy")
        accepted, _ = generate_queries(controversy)

        texts = [q["text"] for q in accepted]

        self.assertIn("Katherine Parkinson assault", texts)
        self.assertIn("Katherine Parkinson assault interview", texts)


if __name__ == "__main__":
    unittest.main()
