"""
Image purpose (why a photo is needed) as a second navigation dimension
next to the source (where it was found).

    venv\\Scripts\\python -m unittest discover -s tests
"""

import os
import re
import sys
import tempfile
import unittest

os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

import auth  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402
import projects  # noqa: E402
from research.query_templates import CATEGORIES  # noqa: E402
from research.research_tasks import build_research_tasks  # noqa: E402
from verification import identity  # noqa: E402


GERARD = (
    "During the show, he played Captain William 'Buck' Rogers. He married Connie Sellecca "
    "in 1979 and they had a son. He later made a documentary about his sobriety."
)


def gerard_plan():
    return build_research_tasks(
        "Gil Gerard", "Capt. William 'Buck' Rogers", GERARD,
        show="Buck Rogers in the 25th Century", show_years=[1979], reference_year=2026
    )


class PurposeFromSearchIntent(unittest.TestCase):

    def test_then_and_character_are_separate_purposes(self):

        plan = gerard_plan()

        by_kind = {i["kind"]: i["category"] for i in plan["intents"]}

        self.assertEqual(by_kind["era"], "then")
        self.assertEqual(by_kind["character"], "character")
        self.assertEqual(by_kind["current"], "current")
        self.assertEqual(CATEGORIES["then"]["label"], "Then")
        self.assertEqual(CATEGORIES["current"]["label"], "Now")
        self.assertEqual(CATEGORIES["relationship"]["label"], "Love Life")

    def test_every_query_carries_its_purpose(self):

        for intent in gerard_plan()["intents"]:
            self.assertIn(intent["category"], CATEGORIES)
            self.assertTrue(intent["queries"], intent["label"])

    def test_purposes_come_from_the_script(self):
        """Love Life / Family exist for Gerard only because the script mentions them."""

        categories = {i["category"] for i in gerard_plan()["intents"]}

        self.assertTrue({"then", "current", "character", "relationship", "family"} <= categories)
        self.assertNotIn("controversy", categories)

    def test_never_asks_for_a_then_and_now_collage(self):

        for intent in gerard_plan()["intents"]:
            for query in intent["queries"]:
                self.assertNotRegex(query["text"].lower(), r"then\s*(and|&|vs\.?)\s*now|before\s*(and\s*)?after")

        # And both eras exclude ready-made comparison graphics where the engine allows.
        self.assertIn("then and now", CATEGORIES["then"]["exclude"])
        self.assertIn("then and now", CATEGORIES["current"]["exclude"])

    def test_then_photos_are_checked_against_the_young_face(self):
        self.assertIn("then", identity.THEN_CATEGORIES)
        self.assertNotIn("current", identity.THEN_CATEGORIES)


class LegacyDataMigration(unittest.TestCase):

    def test_old_era_intents_become_then(self):

        db.init_db()

        project = projects.create_project("Legacy", "script", projects.default_settings(), "")
        member = db.insert("cast_members", project_id=project, position=0, actor="A B",
                           character="C", section_text="", notes_json="{}", enabled=1)

        era = db.insert("intents", cast_member_id=member, position=0, category="character",
                        label="During", params_json=db.dumps({"kind": "era"}))
        role = db.insert("intents", cast_member_id=member, position=1, category="character",
                         label="As C", params_json=db.dumps({"kind": "character"}))

        db.init_db()
        db.init_db()  # safe to repeat

        category = lambda i: db.query_one("SELECT category FROM intents WHERE id = ?", (i,))["category"]

        self.assertEqual(category(era), "then")
        self.assertEqual(category(role), "character")


class ResultsPageNavigation(unittest.TestCase):

    @classmethod
    def setUpClass(cls):

        db.init_db()

        cls.project = projects.create_project("Buck Rogers", "script", projects.default_settings(), "")
        cls.member = db.insert("cast_members", project_id=cls.project, position=0, actor="Gil Gerard",
                               character="Buck Rogers", section_text="", notes_json="{}", enabled=1)

        cls.intents = {}

        for position, (category, kind) in enumerate([
            ("then", "era"), ("current", "current"), ("relationship", "relationship")
        ]):
            intent = db.insert("intents", cast_member_id=cls.member, position=position, category=category,
                               label=category, goal=category, params_json=db.dumps({"kind": kind, "params": {}}))
            query = db.insert("queries", intent_id=intent, position=0, text=f"Gil Gerard {category}",
                              template_id="t", status="accepted", enabled=1)
            cls.intents[category] = (intent, query)

        def result(category, source, n, hidden=None, primary=1):
            intent, query = cls.intents[category]
            db.insert("results", project_id=cls.project, cast_member_id=cls.member, intent_id=intent,
                      query_id=query, source_id=source, rank=n, title=f"{category} {n}",
                      page_url=f"https://x.com/{category}/{source}/{n}",
                      image_url=f"https://x.com/{category}/{source}/{n}.jpg",
                      thumbnail_url=f"https://x.com/{category}/{source}/{n}.jpg",
                      found_at=db.now(), identity_status="verified", group_key=f"{category}{source}{n}",
                      is_primary=primary, hidden_reason=hidden)

        for n in range(3):
            result("then", "google", n)
        for n in range(2):
            result("current", "bing", n)
        result("relationship", "pinterest", 0)
        result("relationship", "google", 1)
        result("relationship", "google", 2, hidden="wrong_person")   # removed: not counted

        auth.save_account("Tester", "password123")

    def setUp(self):
        auth._failures.clear()   # the auth tests trip the sign-in pause on purpose
        self.client = main.app.test_client()
        self.client.post("/login", data={"name": "Tester", "password": "password123"})

    def page(self):
        return self.client.get(f"/projects/{self.project}/results?cast={self.member}").get_data(as_text=True)

    def chip_count(self, html, purpose):
        match = re.search(
            rf'data-purpose="{purpose}"[^>]*>\s*[^<]*<span class="chip-count">(\d+)</span>', html
        )
        return int(match.group(1)) if match else None

    def test_purpose_bar_has_real_counts(self):

        html = self.page()

        self.assertEqual(self.chip_count(html, "all"), 7)
        self.assertEqual(self.chip_count(html, "then"), 3)
        self.assertEqual(self.chip_count(html, "current"), 2)
        self.assertEqual(self.chip_count(html, "relationship"), 2)  # the removed one is not counted

    def test_only_this_cast_members_purposes_are_offered(self):

        html = self.page()

        self.assertIn(">\n                        Love Life", html)
        self.assertNotIn('data-purpose="controversy"', html)

    def test_sections_and_cards_carry_both_dimensions(self):

        html = self.page()

        self.assertIn('class="category" data-purpose="then"', html)
        self.assertIn('data-sources="pinterest"', html)

    def test_source_navigation_is_still_there(self):

        html = self.page()

        self.assertIn('data-source="all"', html)
        for source in ("google", "bing", "pinterest"):
            self.assertIn(f'class="filter-chip source-chip" data-source="{source}"', html)
        self.assertIn('id="show-hidden"', html)


if __name__ == "__main__":
    unittest.main()
